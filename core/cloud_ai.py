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


def build_analysis_payload(storage: FlowStorage, graph: PersonalGraph) -> dict[str, Any]:
    existing_l4 = {r["code"]: r for r in storage.list_l4_rules()}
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
        existing_l4 = {r["code"]: r for r in self.storage.list_l4_rules()}
        promoted_l4, demoted, typos = [], [], []

        for item in payload["frequent_4code_words"]:
            if item["commits"] >= 4 and item["rejects"] == 0 and item["code"] not in existing_l4:
                promoted_l4.append(item)
                if apply_changes:
                    self.storage.upsert_l4_rule(
                        item["code"], "whitelist", item["word"], min(0.98, 0.90 + 0.015 * item["commits"]), "stats", "高频无否决"
                    )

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

        summary = f" 规则更新：新晋 L4 {len(promoted_l4)} 个，拉黑 {len(demoted)} 个，纠错 {len(typos)} 条。" if (promoted_l4 or demoted or typos) else ""
        return {"summary": summary, "promoted_l4": promoted_l4, "demoted": demoted, "typos": typos}

    def _call_cloud(self, base_url: str, api_key: str, model: str, payload: dict[str, Any]) -> dict[str, Any] | None:
        url = f"{base_url.strip().rstrip('/')}/chat/completions"
        prompt = (
            "你是自然码双拼（含 z=zh, c=ch, s=sh 三模糊音）中转区数据清洗与知识图谱构建引擎。\n"
            "严格规则：\n"
            "- L2（2键）只能是单字（len=1），可用于高频尾单字（如 输入+fa->法、数据+ku->库、我+de->的）；\n"
            "- L4（4键）只能是两字词（len=2）；\n"
            "- L6（6键三字）与 L8（8键四字）严格约束：绝不允许收录「可以自然拆成两个独立词」的组合！"
            "例如「知识图谱」（=知识+图谱）、「他们的」（=他们+的）、「输入法」（=输入+法，应走 L4+L2单字）一律禁止放入 promote_l68；"
            "只收录前两字不成词或固定不可拆的三字/四字整体词（如 为什么、没关系、没办法、乱七八糟、一塌糊涂）。\n"
            "请处理 pending_staging（中转区原始片段，含 gap_sec 间隔与 end_reason）：\n"
            "1. 若相邻片段因切屏(window_switch)/停顿(idle)导致一句话断成两半，请拼合还原为完整句放入 clean_sentences，并把其中的 words 重新切分为干净完整的真实词条（修复类似 是不+是、也应+该、打的 这类打字切碎残片）；\n"
            "2. 对废话残片、重复刷屏、测试乱码放入 discard_ids，绝不入库；\n"
            "3. graph_edges 只提炼真正有语义关联的「实义两字概念词或常用英文词」（如 自动→上屏、显示→习惯、默认→候选、代码→bug），严禁把单字（的/我/了/就/个）或虚词停用词（就是/这个/但是/没有/时候/有点/一样）写入图谱；\n"
            "4. 仅基于清洗后的完整高质量句子，提炼无歧义 L4 两字词、L2 单字规则、不可拆 L6/L8 词与专业词。\n"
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
            with urllib.request.urlopen(req, timeout=35) as resp:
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

        for it in res.get("promote_l2_single") or []:
            pw = str(it.get("prev_word", "")).strip()
            w = str(it.get("word", "")).strip()
            tc = str(it.get("trigger_code", "")).strip().lower() or (word_to_zrm_codes(w, 1)[0] if word_to_zrm_codes(w, 1) else "")
            rk = f"{pw}|{tc}"
            if pw and len(w) == 1 and len(tc) == 2 and existing_l2.get(rk, {}).get("status") != "downgraded":
                self.storage.upsert_l2_rule(pw, tc, w, 0.95, "active" if auto_l2 else "pending", "cloud_ai", str(it.get("reason", "")))
                applied["l2"].append({"rule_key": rk, "word": w})

        for it in res.get("promote_l68") or []:
            w = str(it.get("word", "")).strip()
            c = str(it.get("code", "")).strip().lower() or (word_to_zrm_codes(w, 1)[0] if word_to_zrm_codes(w, 1) else "")
            if ((len(w) == 3 and len(c) == 6) or (len(w) == 4 and len(c) == 8)) and existing_l4.get(c, {}).get("mode") != "blacklist":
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
