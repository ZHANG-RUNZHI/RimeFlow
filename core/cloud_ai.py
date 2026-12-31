"""
Cloud AI Denoise, Stitch, Deduplicate & Knowledge Graph Ingestion Pipeline for zrm-flow.

Bronze (staging_sentences) -> Silver (Stitch / Denoise / Dedup) -> Gold (sentences + PersonalGraph + Rules):
- Raw fragments NEVER pollute PersonalGraph directly.
- Cloud AI (OpenAI-compatible) inspects pending staging items (with timestamps, scene, and end_reason):
  1. Stitches broken halves interrupted by Alt+Tab / window switches
  2. Discards noise (abandoned halves, stray chars, repeated spam, test input)
  3. Deduplicates repeated sentences
  4. Writes ONLY verified clean sentences & high-value semantic edges into PersonalGraph and Rules.
- Includes a clean deterministic fallback denoiser when Cloud AI is not configured or offline.
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from collections import defaultdict
from typing import Any

from core.graph import PersonalGraph, is_graph_concept, is_seq_token
from core.policy import PolicyCompiler
from core.storage import FlowStorage
from core.zrm_codec import word_to_zrm_codes

ZH_CHARS_RE = re.compile(r"[\u4e00-\u9fff]")
ZH_ONLY_RE = re.compile(r"^[\u4e00-\u9fff]+$")
ABA_NEG_RE = re.compile(r"([\u4e00-\u9fff])[不没]\1")
ABAB_RE = re.compile(r"([\u4e00-\u9fff])([\u4e00-\u9fff])\1\2")
AABB_RE = re.compile(r"([\u4e00-\u9fff])\1([\u4e00-\u9fff])\2")

L2_GENERIC_PARTICLES = set(
    "的了吗吧啊呢个着过在就都也还要会想说做用有出来去到上下里中后"
    "我你他她它让把给跟被向往从对和与或但而很真太挺多小大好一二三四五六七八九十是"
)
L2_BAD_PREV_WORDS = {
    "让他", "给他", "把你", "给我", "让你", "让我", "把他", "帮我", "帮你",
    "对你", "跟我", "跟你", "那很", "你要", "在他", "在她", "在你", "在我",
    "一个", "这个", "那个", "用了", "做了", "写了", "打了", "看了", "说了",
}
L2_PRONOUNS = {"我", "你", "他", "她", "它"}
L2_PRONOUN_TAILS = {"的", "们", "就", "也", "会", "要", "想", "说", "在"}

L68_BAD_TAILS = set("的了吗吧啊呢就都也我你他她它这那在和与")
L68_BAD_NEG_HEADS = set("我你他她它这那也都就再又只才很太真挺")
L68_COMPLEMENT_VERBS = set("做用找看听想来去跑打写记买吃睡懂猜搞弄解学差还受免走动开起回出进过干拿放")
L68_COMPLEMENT_TAILS = {
    "不到", "不了", "不起", "不住", "不动", "不出", "不开", "不下", "不上",
    "不过", "不错", "不多", "不定", "不行", "不对", "不见", "习惯", "没有",
}
L68_KNOWN_INDIVISIBLE = (
    "为什么", "怎么样", "怎么了", "怎么办", "没关系", "没办法", "不一定", "差不多",
    "一下子", "一会儿", "基本上", "实际上", "大部分", "大多数", "事实上", "还不错",
    "乱七八糟", "一塌糊涂", "不可思议", "莫名其妙", "理所当然", "顺理成章", "一模一样",
    "用不习惯", "看不习惯", "听不习惯", "想不明白", "搞不明白", "说不清楚", "看不清楚",
    "无论如何", "总而言之", "换句话说",
)

QWERTY_ADJ: dict[str, str] = {
    "q": "wa", "w": "qeas", "e": "wrds", "r": "etfd", "t": "rygf",
    "y": "tuhg", "u": "yijh", "i": "uokj", "o": "iplk", "p": "ol",
    "a": "qwsz", "s": "qwedxza", "d": "werfcxs", "f": "ertgvcd", "g": "rtyhbvf",
    "h": "tyujnbg", "j": "yuikmnh", "k": "uiolmj", "l": "iopk",
    "z": "asx", "x": "zsdc", "c": "xdfv", "v": "cfgb", "b": "vghn", "n": "bhjm", "m": "njk",
}


def is_adjacent_typo(wrong: str, right: str) -> bool:
    if len(wrong) != len(right) or wrong == right:
        return False
    diffs = [(a, b) for a, b in zip(wrong, right) if a != b]
    if len(diffs) == 1:
        a, b = diffs[0]
        return b in QWERTY_ADJ.get(a, "") or a in QWERTY_ADJ.get(b, "")
    return len(diffs) == 2 and sorted(wrong) == sorted(right)


def test_cloud_connection(base_url: str, api_key: str, model: str) -> dict[str, Any]:
    url = f"{base_url.strip().rstrip('/')}/chat/completions"
    t0 = time.perf_counter()
    body = json.dumps(
        {"model": model.strip(), "max_tokens": 16, "temperature": 0, "messages": [{"role": "user", "content": "Reply OK"}]}
    ).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if api_key.strip():
        headers["Authorization"] = f"Bearer {api_key.strip()}"
    try:
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=15) as resp:
            reply = json.loads(resp.read().decode("utf-8"))["choices"][0]["message"]["content"].strip()
            return {"ok": True, "latency_ms": int((time.perf_counter() - t0) * 1000), "reply": reply[:60]}
    except urllib.error.HTTPError as exc:
        return {"ok": False, "error": f"HTTP {exc.code}: {exc.read().decode('utf-8', errors='replace')[:180]}"}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def _ingest_clean_sentence_into_graph(graph: PersonalGraph, words: list[str], scene: str) -> None:
    graph.learn_sentence(words, scene=scene)


def _is_noise_text(text: str, end_reason: str) -> tuple[bool, str]:
    zh = ZH_CHARS_RE.findall(text)
    if len(zh) < 2:
        return True, "过短单字残片"
    if len(set(zh)) <= 1:
        return True, "重复单字噪声"
    if end_reason in ("window_switch", "idle") and len(zh) < 4:
        return True, "中断半截残片"
    return False, ""


def _local_clean_staging(
    staging_items: list[dict[str, Any]], recent_formal_texts: set[str]
) -> tuple[list[dict[str, Any]], list[tuple[int, str]]]:
    """
    Deterministic Bronze -> Gold cleaner:
    1. Stitch consecutive same-scene/same-hwnd fragments where the first ended in window_switch/idle within 45s.
    2. Filter noise fragments.
    3. Deduplicate repeated sentences.
    Returns (clean_sentences, discarded_pairs[(id, reason)]).
    """
    if not staging_items:
        return [], []

    # Step 1: Stitch interrupted consecutive fragments
    stitched: list[dict[str, Any]] = []
    for item in staging_items:
        if stitched:
            prev = stitched[-1]
            gap = item["created_at"] - prev["last_ts"]
            same_ctx = (prev["scene"] == item["scene"]) and (
                prev["hwnd"] == item["hwnd"] or prev["hwnd"] == 0 or item["hwnd"] == 0
            )
            prev_interrupted = prev["end_reason"] in ("window_switch", "idle")
            if same_ctx and prev_interrupted and 0 <= gap <= 45.0:
                prev["text"] = prev["text"] + item["text"]
                prev["words"] = prev["words"] + item["words"]
                prev["merged_ids"].append(item["id"])
                prev["end_reason"] = item["end_reason"]
                prev["last_ts"] = item["created_at"]
                continue

        stitched.append(
            {
                "text": item["text"],
                "words": list(item["words"]),
                "scene": item["scene"],
                "hwnd": item["hwnd"],
                "end_reason": item["end_reason"],
                "merged_ids": [item["id"]],
                "last_ts": item["created_at"],
            }
        )

    # Step 2 & 3: Denoise & Deduplicate
    clean: list[dict[str, Any]] = []
    discarded: list[tuple[int, str]] = []
    seen_texts = set(recent_formal_texts)

    for grp in stitched:
        norm = re.sub(r"[，。！？；、\s]+", "", grp["text"])
        noisy, reason = _is_noise_text(grp["text"], grp["end_reason"])
        if noisy:
            for sid in grp["merged_ids"]:
                discarded.append((sid, reason))
            continue
        if norm in seen_texts:
            for sid in grp["merged_ids"]:
                discarded.append((sid, "重复去重"))
            continue
        seen_texts.add(norm)
        clean.append(grp)

    return clean, discarded


def _count_l2_pair_occurrences(
    storage: FlowStorage,
    pending_staging: list[dict[str, Any]],
) -> tuple[dict[tuple[str, str], int], dict[tuple[str, str], str]]:
    """Aggregate real observed frequencies of (prev_word, single_char) across transition_stats + sentences."""
    trans_counts: dict[tuple[str, str], tuple[int, str]] = {}
    for row in storage.list_transition_stats(150):
        pw = str(row.get("prev_word", "")).strip()
        w = str(row.get("word", "")).strip()
        c = str(row.get("code", "")).strip().lower()
        if int(row.get("rejects") or 0) > 0 or len(w) != 1 or len(c) != 2:
            continue
        acc = int(row.get("accepts") or 0)
        if acc > 0:
            prev_acc, _ = trans_counts.get((pw, w), (0, c))
            if acc > prev_acc:
                trans_counts[(pw, w)] = (acc, c)

    sent_counts: dict[tuple[str, str], int] = defaultdict(int)
    corpus_lists: list[list[str]] = [s["words"] for s in storage.list_sentences(120)] + [
        p["words"] for p in pending_staging
    ]
    for ws in corpus_lists:
        for i in range(1, len(ws)):
            pw, nw = str(ws[i - 1]).strip(), str(ws[i]).strip()
            if len(nw) == 1 and ZH_ONLY_RE.fullmatch(nw) and ZH_ONLY_RE.fullmatch(pw):
                sent_counts[(pw, nw)] += 1

    counts: dict[tuple[str, str], int] = {}
    codes_map: dict[tuple[str, str], str] = {}
    for pair in set(trans_counts.keys()) | set(sent_counts.keys()):
        t_cnt, t_code = trans_counts.get(pair, (0, ""))
        counts[pair] = max(t_cnt, sent_counts.get(pair, 0))
        if t_code:
            codes_map[pair] = t_code
    return counts, codes_map


def _mine_l2_candidates(
    storage: FlowStorage,
    pending_staging: list[dict[str, Any]],
    existing_l2: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Mine strictly recurring (count >= 2, generic >= 3) contextual single-char candidates."""
    counts, codes_map = _count_l2_pair_occurrences(storage, pending_staging)
    out: list[dict[str, Any]] = []
    for (pw, nw), cnt in counts.items():
        if len(nw) != 1 or not ZH_ONLY_RE.fullmatch(nw) or not ZH_ONLY_RE.fullmatch(pw):
            continue
        if pw.endswith(("不", "没")) or pw in L2_BAD_PREV_WORDS:
            continue
        if not (len(pw) == 2 or (pw in L2_PRONOUNS and nw in L2_PRONOUN_TAILS)):
            continue
        is_generic = nw in L2_GENERIC_PARTICLES
        # Hard frequency floor: never feed 1-time flukes (like "用户+日") to Cloud AI or local pass!
        min_needed = 3 if is_generic else 2
        if cnt < min_needed:
            continue
        t_code = codes_map.get((pw, nw), "")
        codes = [t_code] if len(t_code) == 2 else word_to_zrm_codes(nw, 1)
        if not codes or len(codes[0]) != 2:
            continue
        tc = codes[0]
        rk = f"{pw}|{tc}"
        if rk in existing_l2:
            continue
        out.append(
            {
                "prev_word": pw,
                "trigger_code": tc,
                "word": nw,
                "count": cnt,
                "is_generic": is_generic,
            }
        )
    out.sort(key=lambda x: (-x["count"], x["is_generic"], x["prev_word"]))
    return out[:15]


def _mine_l68_candidates(
    storage: FlowStorage,
    pending_staging: list[dict[str, Any]],
    existing_l68: dict[str, dict[str, Any]],
    blacklist: set[str],
) -> list[dict[str, Any]]:
    """Mine strictly non-decomposable 3/4-char candidates from word_stats + fragmented sentences."""
    cand_map: dict[str, dict[str, Any]] = {}

    def add_cand(word: str, kind: str, broken_split: bool = False, weight: int = 1) -> None:
        if len(word) not in (3, 4) or not ZH_ONLY_RE.fullmatch(word):
            return
        if word[-1] in L68_BAD_TAILS and word not in L68_KNOWN_INDIVISIBLE:
            return
        codes = word_to_zrm_codes(word, 1)
        expected_len = 6 if len(word) == 3 else 8
        if not codes or len(codes[0]) != expected_len:
            return
        code = codes[0]
        if code in existing_l68 or code in blacklist:
            return
        cur = cand_map.get(word)
        if not cur:
            cand_map[word] = {
                "code": code,
                "word": word,
                "kind": kind,
                "count": weight,
                "broken_split": broken_split,
            }
        else:
            cur["count"] += weight
            cur["broken_split"] = bool(cur["broken_split"] or broken_split)
            if kind in ("aba_neg", "known_indivisible"):
                cur["kind"] = kind

    for r in storage.get_all_word_stats():
        w = str(r.get("word", "")).strip()
        if len(w) in (3, 4) and ZH_ONLY_RE.fullmatch(w) and int(r.get("commits") or 0) >= 2 and int(r.get("auto_rejects") or 0) == 0:
            add_cand(w, "direct_typed", broken_split=False, weight=int(r["commits"]))

    docs = [{"text": s["text"], "words": s["words"]} for s in storage.list_sentences(120)] + [
        {"text": p["text"], "words": p["words"]} for p in pending_staging
    ]
    for doc in docs:
        text = str(doc.get("text", ""))
        words = [str(w).strip() for w in (doc.get("words") or []) if str(w).strip()]
        word_set = set(words)

        for m in ABA_NEG_RE.finditer(text):
            w = m.group(0)
            add_cand(w, "aba_neg", broken_split=(w not in word_set))

        for phrase in L68_KNOWN_INDIVISIBLE:
            if phrase in text:
                add_cand(phrase, "known_indivisible", broken_split=(phrase not in word_set))

        for m in AABB_RE.finditer(text):
            if m.group(1) != m.group(2):
                add_cand(m.group(0), "redup_4", broken_split=(m.group(0) not in word_set))

        for i in range(len(words) - 1):
            w1, w2 = words[i], words[i + 1]
            # Broken 2+1 negative complement (e.g. ["还不", "错"] -> "还不错", ["差不", "多"] -> "差不多")
            if len(w1) == 2 and len(w2) == 1 and w1[1] in ("不", "没") and ZH_ONLY_RE.fullmatch(w1 + w2):
                if w1[0] not in L68_BAD_NEG_HEADS and (w2 not in L68_BAD_TAILS or (w2 == "了" and w1[1] == "不")):
                    if w1[0] != w2:  # A不A already handled as aba_neg
                        add_cand(w1 + w2, "broken_neg_3", broken_split=True)
            # Broken 1+2 negative complement (e.g. ["做", "不到"] -> "做不到", ["找", "不到"] -> "找不到")
            elif len(w1) == 1 and len(w2) == 2 and w1 in L68_COMPLEMENT_VERBS and w2 in L68_COMPLEMENT_TAILS:
                if w1 != w2[1]:  # A没A already handled as aba_neg
                    add_cand(w1 + w2, "broken_neg_3", broken_split=True)

    # Filter out low-confidence one-offs before feeding Cloud AI
    filtered = [
        c
        for c in cand_map.values()
        if c["count"] >= 2
        or (c["broken_split"] and c["kind"] in ("aba_neg", "known_indivisible", "broken_neg_3"))
    ]
    filtered.sort(key=lambda x: (-x["count"], not x["broken_split"], x["word"]))
    return filtered[:15]


def build_analysis_payload(storage: FlowStorage, graph: PersonalGraph) -> dict[str, Any]:
    existing_l4 = {r["code"]: r for r in storage.list_l4_rules()}
    existing_l2 = {r["rule_key"]: r for r in storage.list_l2_rules()}
    existing_l68 = {r["code"]: r for r in storage.list_l68_rules()}
    blacklist = {c for c, r in existing_l4.items() if r.get("mode") == "blacklist"}
    pending_staging = storage.list_staging(status="pending", limit=40)

    staging_digest = []
    prev_ts: float | None = None
    for s in pending_staging:
        gap = round(s["created_at"] - prev_ts, 1) if prev_ts is not None else 0.0
        prev_ts = s["created_at"]
        staging_digest.append(
            {
                "id": s["id"],
                "scene": s["scene"],
                "end_reason": s["end_reason"],
                "gap_sec": gap,
                "text": s["text"],
                "words": s["words"],
            }
        )

    freq_words = [
        {"code": r["code"], "word": r["word"], "commits": r["commits"], "rejects": r["auto_rejects"]}
        for r in storage.get_all_word_stats()
        if len(r["code"]) == 4 and len(r["word"]) == 2 and r["commits"] >= 2 and r["code"] not in existing_l4
    ][:25]
    l2_candidates = _mine_l2_candidates(storage, pending_staging, existing_l2)
    l68_candidates = _mine_l68_candidates(storage, pending_staging, existing_l68, blacklist)
    rejections = [
        {
            "level": a["level"],
            "code": a["trigger_code"],
            "wrong": a["committed"],
            "right": a["corrected_to"],
            "sentence": a["sentence_before"],
        }
        for a in storage.list_auto_commits(40)
        if a["verdict"] in ("rejected", "blacklisted")
    ][:20]

    typo_pairs: dict[tuple[str, str, str], int] = defaultdict(int)
    for ev in storage.get_recent_raw_events(200):
        if ev["event_type"] == "correction_pair":
            p = ev["payload"]
            wc, rc, rw = str(p.get("wrong_code", "")).lower(), str(p.get("right_code", "")).lower(), str(p.get("right_word", ""))
            if len(wc) == 4 and len(rc) == 4 and rw and is_adjacent_typo(wc, rc):
                typo_pairs[(wc, rc, rw)] += 1

    return {
        "pending_staging": staging_digest,
        "frequent_4code_words": freq_words,
        "l2_candidates": l2_candidates,
        "l68_candidates": l68_candidates,
        "recent_rejections": rejections,
        "typo_pairs": [{"wrong_code": a, "correct_code": b, "word": c, "count": n} for (a, b, c), n in typo_pairs.items()][:12],
        "top_graph_edges": graph.snapshot_for_ui(max_edges=25)["edges"],
    }


class CloudHabitAnalyzer:
    def __init__(self, storage: FlowStorage, graph: PersonalGraph, policy: PolicyCompiler) -> None:
        self.storage = storage
        self.graph = graph
        self.policy = policy
        self._last_cloud_error: str = ""

    def run_analysis(self, apply_changes: bool = True) -> dict[str, Any]:
        st = self.storage.get_settings()
        pending = self.storage.list_staging(status="pending", limit=40)
        payload = build_analysis_payload(self.storage, self.graph)
        self._last_cloud_error = ""

        # Always run stat-based rule hygiene (demotions & typos)
        stat_res = self._local_rule_pass(payload, apply_changes)

        # Path A: Cloud AI performs semantic stitching + denoising + deduplication + graph enrichment!
        if st.get("cloud_ai_enabled") and st.get("cloud_ai_base_url") and st.get("cloud_ai_api_key") and st.get("cloud_ai_model"):
            cloud_res = self._call_cloud(
                str(st["cloud_ai_base_url"]), str(st["cloud_ai_api_key"]), str(st["cloud_ai_model"]), payload
            )
            if cloud_res:
                applied = self._apply_cloud(cloud_res, pending, st) if apply_changes else {}
                if apply_changes:
                    pruned_hubs = self.graph.prune_low_idf_hubs()
                    if pruned_hubs:
                        applied["tfidf_pruned"] = pruned_hubs
                self.policy.export_lua()
                return self.storage.save_report(
                    provider=f"cloud:{st['cloud_ai_model']}",
                    summary=cloud_res.get("summary") or stat_res["summary"],
                    details={"stats": stat_res, "cloud": cloud_res, "applied": applied},
                )

        # Path B: Local deterministic staging cleaner (stitch + denoise + dedup) -> commit clean only to Gold!
        recent_norm = {re.sub(r"[，。！？；、\s]+", "", s["text"]) for s in self.storage.list_sentences(20)}
        clean_groups, discarded = _local_clean_staging(pending, recent_norm)
        stitched_count = 0
        pruned_hubs: list[str] = []
        if apply_changes:
            for grp in clean_groups:
                if len(grp["merged_ids"]) > 1:
                    stitched_count += 1
                self.storage.save_sentence(grp["text"], grp["words"], grp["scene"], source="local_cleaned")
                _ingest_clean_sentence_into_graph(self.graph, grp["words"], grp["scene"])
                note = f"拼接 {len(grp['merged_ids'])} 条后入库" if len(grp["merged_ids"]) > 1 else "已清洗入库"
                self.storage.mark_staging(grp["merged_ids"], "cleaned", note)
            for sid, reason in discarded:
                self.storage.mark_staging([sid], "discarded", reason)
            pruned_hubs = self.graph.prune_low_idf_hubs()
            self.policy.export_lua()

        err_note = f"（云端调用失败已降级本地：{self._last_cloud_error}）" if self._last_cloud_error else ""
        idf_note = f" TF-IDF 自动剔除非关键词节点 {len(pruned_hubs)} 个。" if pruned_hubs else ""
        summary = (
            f"中转区清洗完成{err_note}：处理 {len(pending)} 条 → 入库 {len(clean_groups)} 条"
            f"（其中拼接断句 {stitched_count} 组）、去噪/去重丢弃 {len(discarded)} 条。{idf_note}"
            f"{stat_res['summary']}"
        )
        return self.storage.save_report(
            provider="local_cleaner",
            summary=summary,
            details={"cleaned": len(clean_groups), "stitched": stitched_count, "discarded": len(discarded), "stats": stat_res, "cloud_error": self._last_cloud_error},
        )

    def _local_rule_pass(self, payload: dict[str, Any], apply_changes: bool) -> dict[str, Any]:
        st = self.storage.get_settings()
        auto_l2 = bool(st.get("l2_auto_promote", False))
        existing_l4 = {r["code"]: r for r in self.storage.list_l4_rules()}
        existing_l2 = {r["rule_key"]: r for r in self.storage.list_l2_rules()}
        existing_l68 = {r["code"]: r for r in self.storage.list_l68_rules()}
        promoted_l4, promoted_l2, promoted_l68, demoted, typos = [], [], [], [], []

        for item in payload["frequent_4code_words"]:
            if item["commits"] >= 4 and item["rejects"] == 0 and item["code"] not in existing_l4:
                promoted_l4.append(item)
                if apply_changes:
                    self.storage.upsert_l4_rule(
                        item["code"], "whitelist", item["word"], min(0.98, 0.90 + 0.015 * item["commits"]), "stats", "高频无否决"
                    )

        # Active local L2 single-char contextual rule mining
        for item in payload.get("l2_candidates") or []:
            pw, tc, w = item["prev_word"], item["trigger_code"], item["word"]
            cnt = int(item.get("count", 0))
            min_cnt = 3 if item.get("is_generic") else 2
            rk = f"{pw}|{tc}"
            if cnt >= min_cnt and rk not in existing_l2 and existing_l4.get(tc, {}).get("mode") != "blacklist":
                promoted_l2.append(item)
                if apply_changes:
                    self.storage.upsert_l2_rule(
                        pw,
                        tc,
                        w,
                        min(0.97, 0.90 + 0.02 * cnt),
                        "active" if auto_l2 else "pending",
                        "stats",
                        f"高频尾字搭配 ({cnt}次)",
                    )

        # Active local L6/L8 non-decomposable 3/4-char fixed word mining
        for item in payload.get("l68_candidates") or []:
            code, w, kind = item["code"], item["word"], item.get("kind", "")
            cnt = int(item.get("count", 0))
            broken = bool(item.get("broken_split"))
            if code in existing_l68 or existing_l4.get(code, {}).get("mode") == "blacklist":
                continue
            qualify = (
                (kind in ("aba_neg", "broken_neg_3", "known_indivisible") and (cnt >= 2 or broken))
                or (kind in ("redup_4", "direct_typed") and cnt >= 2)
            )
            if qualify:
                promoted_l68.append(item)
                if apply_changes:
                    reason = "不可拆固定词（切分修复）" if broken else "高频不可拆固定词"
                    self.storage.upsert_l68_rule(code, w, 0.95, "stats", reason)

        rej_cnt: dict[str, int] = defaultdict(int)
        for r in payload["recent_rejections"]:
            if r["level"] == "L4" and len(r["code"]) == 4:
                rej_cnt[r["code"]] += 1
        for code, cnt in rej_cnt.items():
            if cnt >= 2 and existing_l4.get(code, {}).get("mode") != "blacklist":
                demoted.append({"code": code, "rejects": cnt})
                if apply_changes:
                    self.storage.upsert_l4_rule(code, "blacklist", "", 0.0, "stats_demoted", "多次撤回")

        for tp in payload["typo_pairs"]:
            typos.append(tp)
            if apply_changes:
                self.storage.upsert_typo(tp["wrong_code"], tp["correct_code"], tp["word"], 0.88, False, True, "learned", False)

        parts = []
        if promoted_l4:
            parts.append(f"L4 {len(promoted_l4)} 个")
        if promoted_l2:
            parts.append(f"二码单字 {len(promoted_l2)} 个")
        if promoted_l68:
            parts.append(f"三四字词 {len(promoted_l68)} 个")
        if demoted:
            parts.append(f"屏蔽 {len(demoted)} 个")
        if typos:
            parts.append(f"纠错 {len(typos)} 条")
        summary = f" 规则更新：{'、'.join(parts)}。" if parts else ""
        return {
            "summary": summary,
            "promoted_l4": promoted_l4,
            "promoted_l2": promoted_l2,
            "promoted_l68": promoted_l68,
            "demoted": demoted,
            "typos": typos,
        }

    def _call_cloud(self, base_url: str, api_key: str, model: str, payload: dict[str, Any]) -> dict[str, Any] | None:
        url = f"{base_url.strip().rstrip('/')}/chat/completions"
        prompt = (
            "你是自然码双拼（含 z=zh, c=ch, s=sh 三模糊音）中转区数据清洗与知识图谱构建引擎。\n"
            "严格规则（宁缺毋滥，宁可留空也绝不收录低频凑数词）：\n"
            "- L2（2键）只能是单字（len=1），**只收录高频且真正构成固定三字构词或强固定搭配的尾单字**（如 输入+fa->法、准确+lv->率、自然+ma->码、手机+dr->端、主要+si->是）；"
            "严禁收录只出现 1 次的普通句子相邻词（如 用户+日、直接+推、方便+你、按键+少、扩展+成、用了+一），也严禁收录漏字残片（如「用户日常」漏打成「用户日」）；若本批没有真正够格的，promote_l2_single 直接返回 []！\n"
            "- L4（4键）只能是两字词（len=2）；\n"
            "- L6（6键三字）与 L8（8键四字）**只收录高频且绝对不可拆分的固定词组**（如 是不是、能不能、有没有、还不错、为什么、差不多、用不习惯、乱七八糟）；"
            "严禁收录可拆组合（如 知识图谱、他们的、输入法——其中输入法走 L2），也严禁收录两字词重复连打（如 开工开工、测试测试）；若没有够格的，promote_l68 直接返回 []！\n"
            "请处理 pending_staging（中转区原始片段，含 gap_sec 间隔与 end_reason）：\n"
            "1. 若相邻片段因切屏(window_switch)/停顿(idle)导致一句话断成两半，请拼合还原为完整句放入 clean_sentences，并把其中的 words 重新切分为干净完整的真实词条（修复类似 是不+是、也应+该、打的 这类打字切碎残片）；\n"
            "2. 对废话残片、重复刷屏、测试乱码放入 discard_ids，绝不入库；\n"
            "3. graph_edges 只提炼真正有语义关联的「实义两字概念词或常用英文词」（如 自动→上屏、显示→习惯、默认→候选、代码→bug），严禁把单字（的/我/了/就/个）或虚词停用词（就是/这个/但是/没有/时候/有点/一样）写入图谱；\n"
            "4. 仅在证据充分、确属用户常用习惯时，克制地从候选列表里精选少量条目写入 promote_l4、promote_l2_single、promote_l68 与 domain_terms。\n"
            "只返回严格合法 JSON（无 Markdown 代码块）：\n"
            "{\n"
            '  "summary": "简短中文清洗与分析总结",\n'
            '  "clean_sentences": [{"text": "完整句", "words": ["两字词1", "两字词2"], "scene": "chat", "merged_ids": [1, 2]}],\n'
            '  "discard_ids": [{"id": 3, "reason": "半截噪声/重复"}],\n'
            '  "graph_edges": [{"src": "词或scene:code", "dst": "两字词", "edge_type": "topic|seq|scene", "weight": 1.2}],\n'
            '  "promote_l4": [{"code": "4码", "word": "两字词", "reason": "无歧义"}],\n'
            '  "promote_l2_single": [{"prev_word": "上文词", "trigger_code": "2码", "word": "单字", "reason": "原因"}],\n'
            '  "promote_l68": [{"code": "6码或8码", "word": "不可拆三字或四字词", "reason": "不可拆原因"}],\n'
            '  "domain_terms": [{"code": "4码", "word": "专业两字词", "reason": "原因"}],\n'
            '  "demote_blacklist": [{"code": "4码", "reason": "原因"}],\n'
            '  "typo_rules": [{"wrong_code": "4码", "correct_code": "4码", "word": "两字词"}]\n'
            "}\n\n"
            f"输入数据：\n{json.dumps(payload, ensure_ascii=False)}"
        )
        body = json.dumps(
            {
                "model": model,
                "temperature": 0.15,
                "messages": [
                    {"role": "system", "content": "只返回合法 JSON。"},
                    {"role": "user", "content": prompt},
                ],
            }
        ).encode("utf-8")
        try:
            req = urllib.request.Request(
                url,
                data=body,
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=120) as resp:
                content = json.loads(resp.read().decode("utf-8"))["choices"][0]["message"]["content"].strip()
                if content.startswith("```"):
                    content = content.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
                parsed = json.loads(content)
                return parsed if isinstance(parsed, dict) else None
        except urllib.error.HTTPError as exc:
            self._last_cloud_error = f"HTTP {exc.code}: {exc.read().decode('utf-8', errors='replace')[:120]}"
            return None
        except Exception as exc:
            self._last_cloud_error = str(exc)[:140]
            return None

    def _apply_cloud(
        self, res: dict[str, Any], pending: list[dict[str, Any]], st: dict[str, Any]
    ) -> dict[str, Any]:
        existing_l4 = {r["code"]: r for r in self.storage.list_l4_rules()}
        existing_l2 = {r["rule_key"]: r for r in self.storage.list_l2_rules()}
        auto_l2 = bool(st.get("l2_auto_promote", False))
        pending_map = {p["id"]: p for p in pending}
        handled_ids: set[int] = set()

        applied: dict[str, Any] = {"cleaned": 0, "discarded": 0, "l4": [], "l2": [], "l68": [], "domain": [], "edges": []}

        # 1. Commit Cloud-cleaned & stitched sentences into formal archive + PersonalGraph!
        for cs in res.get("clean_sentences") or []:
            text = str(cs.get("text", "")).strip()
            words = [str(w).strip() for w in (cs.get("words") or []) if str(w).strip()]
            scene = str(cs.get("scene", "general")).strip() or "general"
            mids = [int(i) for i in (cs.get("merged_ids") or []) if int(i) in pending_map]
            if not words and mids:
                for mid in mids:
                    words.extend(pending_map[mid]["words"])
            if text and words:
                self.storage.save_sentence(text, words, scene, source="cloud_cleaned")
                _ingest_clean_sentence_into_graph(self.graph, words, scene)
                applied["cleaned"] += 1
            if mids:
                note = f"云端拼接 {len(mids)} 条入库" if len(mids) > 1 else "云端清洗入库"
                self.storage.mark_staging(mids, "cleaned", note)
                handled_ids.update(mids)

        # 2. Mark Cloud-identified noise as discarded
        for d in res.get("discard_ids") or []:
            if isinstance(d, dict):
                sid, reason = int(d.get("id", 0)), str(d.get("reason", "云端判噪丢弃"))
            else:
                sid, reason = int(d), "云端判噪丢弃"
            if sid in pending_map and sid not in handled_ids:
                self.storage.mark_staging([sid], "discarded", reason)
                handled_ids.add(sid)
                applied["discarded"] += 1

        # 3. Any remaining pending IDs omitted by Cloud LLM -> run safe local fallback check
        leftover = [p for p in pending if p["id"] not in handled_ids]
        if leftover:
            recent_norm = {re.sub(r"[，。！？；、\s]+", "", s["text"]) for s in self.storage.list_sentences(20)}
            c_left, d_left = _local_clean_staging(leftover, recent_norm)
            for grp in c_left:
                self.storage.save_sentence(grp["text"], grp["words"], grp["scene"], source="local_cleaned")
                _ingest_clean_sentence_into_graph(self.graph, grp["words"], grp["scene"])
                self.storage.mark_staging(grp["merged_ids"], "cleaned", "兜底清洗入库")
                applied["cleaned"] += 1
            for sid, reason in d_left:
                self.storage.mark_staging([sid], "discarded", reason)
                applied["discarded"] += 1

        # 4. Apply Cloud-distilled rules & semantic graph edges
        for it in res.get("promote_l4") or []:
            w = str(it.get("word", "")).strip()
            c = str(it.get("code", "")).strip().lower() or (word_to_zrm_codes(w, 1)[0] if word_to_zrm_codes(w, 1) else "")
            if len(w) == 2 and len(c) == 4 and existing_l4.get(c, {}).get("mode") != "blacklist":
                self.storage.upsert_l4_rule(c, "whitelist", w, 0.95, "cloud_ai", str(it.get("reason", "")))
                applied["l4"].append({"code": c, "word": w})

        # Code-level frequency & quality gate so Cloud AI cannot flood L2/L68 with 1-time flukes
        obs_l2_counts, _ = _count_l2_pair_occurrences(self.storage, pending)
        recent_texts = [s["text"] for s in self.storage.list_sentences(120)] + [p["text"] for p in pending]

        for it in (res.get("promote_l2_single") or [])[:12]:
            if len(applied["l2"]) >= 6:
                break
            pw = str(it.get("prev_word", "")).strip()
            w = str(it.get("word", "")).strip()
            tc = str(it.get("trigger_code", "")).strip().lower() or (word_to_zrm_codes(w, 1)[0] if word_to_zrm_codes(w, 1) else "")
            rk = f"{pw}|{tc}"
            if not (pw and len(w) == 1 and len(tc) == 2 and ZH_ONLY_RE.fullmatch(pw) and ZH_ONLY_RE.fullmatch(w)):
                continue
            if pw.endswith(("不", "没")) or pw in L2_BAD_PREV_WORDS:
                continue
            if existing_l2.get(rk, {}).get("status") == "downgraded" or existing_l4.get(tc, {}).get("mode") == "blacklist":
                continue
            # Require genuine recurrence in user's actual history (never accept 1-time flukes like "用户+日")
            obs_cnt = obs_l2_counts.get((pw, w), 0)
            if obs_cnt == 0:
                phrase = pw + w
                obs_cnt = sum(t.count(phrase) for t in recent_texts)
            min_cnt = 3 if w in L2_GENERIC_PARTICLES else 2
            if obs_cnt < min_cnt:
                continue
            self.storage.upsert_l2_rule(pw, tc, w, 0.95, "active" if auto_l2 else "pending", "cloud_ai", str(it.get("reason", "")))
            applied["l2"].append({"rule_key": rk, "word": w})

        for it in (res.get("promote_l68") or [])[:12]:
            if len(applied["l68"]) >= 6:
                break
            w = str(it.get("word", "")).strip()
            c = str(it.get("code", "")).strip().lower() or (word_to_zrm_codes(w, 1)[0] if word_to_zrm_codes(w, 1) else "")
            if not (((len(w) == 3 and len(c) == 6) or (len(w) == 4 and len(c) == 8)) and ZH_ONLY_RE.fullmatch(w)):
                continue
            if existing_l4.get(c, {}).get("mode") == "blacklist":
                continue
            if w[-1] in L68_BAD_TAILS and w not in L68_KNOWN_INDIVISIBLE:
                continue
            # Block casual 2-char repetitions (e.g. "开工开工", "测试测试") unless heavily repeated
            occ = sum(t.count(w) for t in recent_texts)
            if len(w) == 4 and w[:2] == w[2:] and occ < 3:
                continue
            if occ < 2 and (w not in L68_KNOWN_INDIVISIBLE) and (not ABA_NEG_RE.fullmatch(w)):
                continue
            if self.storage.upsert_l68_rule(c, w, 0.96, "cloud_ai", str(it.get("reason", "不可拆整体词"))):
                applied["l68"].append({"code": c, "word": w})

        for it in res.get("domain_terms") or []:
            w = str(it.get("word", "")).strip()
            c = str(it.get("code", "")).strip().lower() or (word_to_zrm_codes(w, 1)[0] if word_to_zrm_codes(w, 1) else "")
            if len(w) == 2 and len(c) == 4 and c not in existing_l4:
                self.storage.upsert_l4_rule(c, "domain", w, 0.94, "cloud_domain", str(it.get("reason", "")))
                applied["domain"].append({"code": c, "word": w})

        for e in res.get("graph_edges") or []:
            src, dst, et = str(e.get("src", "")).strip(), str(e.get("dst", "")).strip(), str(e.get("edge_type", "topic")).strip()
            wgt = float(e.get("weight", 1.0))
            if et == "seq":
                ok = is_seq_token(src) and is_seq_token(dst)
            elif et in ("topic", "scene"):
                ok = (src.startswith("scene:") or is_graph_concept(src)) and is_graph_concept(dst)
            else:
                ok = False
            if src and dst and ok:
                self.graph.add_edge(src, dst, et, delta=max(0.2, min(2.5, wgt)))
                applied["edges"].append({"src": src, "dst": dst, "edge_type": et})

        for it in res.get("demote_blacklist") or []:
            c = str(it.get("code", "")).strip().lower()
            if len(c) == 4:
                self.storage.upsert_l4_rule(c, "blacklist", "", 0.0, "cloud_demoted", str(it.get("reason", "")))

        for it in res.get("typo_rules") or []:
            wc, cc, w = str(it.get("wrong_code", "")).lower(), str(it.get("correct_code", "")).lower(), str(it.get("word", "")).strip()
            if len(wc) == 4 and len(w) == 2:
                self.storage.upsert_typo(wc, cc, w, 0.90, False, True, "cloud_ai", False)

        return applied
