r"""
L2 (single-char) / L4 (2-char) Policy Compiler & Event Router for zrm-flow.
Atomically exports %USERPROFILE%\.zrm-flow\policy_cache.lua for Rime Lua hot-reloading.
"""

from __future__ import annotations

import os
import re
import threading
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

from core.context_tracker import SentenceTracker, SENTENCE_END_CHARS
from core import feedback
from core.graph import PersonalGraph
from core.keymap import canonical, is_slip
from core.storage import FlowStorage, default_data_dir
from core.zrm_codec import load_char_pinyin

EN_WORD_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{1,23}$")
# Only genuine standalone function/clause single chars may auto-activate Layer-1 3rd-key push;
# content chars (e.g. 干/到/成/来/行/话) must NEVER silently auto-push unless explicitly added by user!
AUTO_SINGLE_PUSH_CHARS = set("的了个和把吧呢吗啊们着被给让就也都再又挺真很太")


def _lua_escape(s: str) -> str:
    return (
        s.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )


def to_lua_value(val: Any, indent: int = 0) -> str:
    pad = " " * indent
    next_pad = " " * (indent + 4)
    if val is None:
        return "nil"
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, float):
        return f"{val:.4f}".rstrip("0").rstrip(".")
    if isinstance(val, int):
        return str(val)
    if isinstance(val, str):
        return f'"{_lua_escape(val)}"'
    if isinstance(val, dict):
        if not val:
            return "{}"
        lines = ["{"]
        for k, v in sorted(val.items(), key=lambda kv: str(kv[0])):
            lines.append(f'{next_pad}["{_lua_escape(str(k))}"] = {to_lua_value(v, indent + 4)},')
        lines.append(f"{pad}}}")
        return "\n".join(lines)
    if isinstance(val, (list, tuple)):
        if not val:
            return "{}"
        return "{ " + ", ".join(to_lua_value(v, indent + 4) for v in val) + " }"
    return "nil"


# The candidate thread reads only a short chain, never an unbounded event log.
MAX_DELTA_BYTES = 32 * 1024


def _policy_delta(old: dict[str, Any], new: dict[str, Any]) -> bytes:
    """Length-delimited Lua table of changed map entries. A missing value deletes a key."""
    rows = []
    for name, values in new.items():
        if name == "version" or values == old.get(name):
            continue
        before = old[name]
        for key in before.keys() | values.keys():
            if before.get(key) != values.get(key):
                rows.append([name, key, values.get(key)])
                if len(rows) > 128:
                    return b""
    body = ("return " + to_lua_value(rows)).encode("utf-8")
    header = f"{old['version']} {new['version']} {len(body)}\n".encode("ascii")
    return header + body if len(header) + len(body) <= MAX_DELTA_BYTES else b""


def warm_file(path: Path) -> None:
    """Move the first read of a newly replaced Windows file off the key path."""
    if os.name != "nt":
        return
    try:
        with path.open("rb", buffering=0) as stream:
            stream.read(128)
    except OSError:
        # A best-effort hint, never a requirement for publishing data.
        pass


class PolicyCompiler:
    def __init__(
        self,
        storage: FlowStorage,
        graph: PersonalGraph,
        tracker: SentenceTracker,
        data_dir: Path | None = None,
    ) -> None:
        self.storage = storage
        self.graph = graph
        self.tracker = tracker
        self.data_dir = data_dir or default_data_dir()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.conditional_enabled = False
        self._export_lock = threading.Lock()
        self._version = int(time.time() * 1000)
        self._published: dict[str, Any] | None = None
        self._deltas: list[bytes] = []

    def build_policy(self) -> dict[str, Any]:
        settings = self.storage.get_settings()

        l4_whitelist: dict[str, dict[str, Any]] = {}
        blacklist: dict[str, bool] = {}
        domain_terms: dict[str, dict[str, Any]] = {}
        pin_words: dict[str, str] = {}

        for r in self.storage.list_l4_rules():
            code, mode = r["code"], r["mode"]
            if mode == "whitelist":
                l4_whitelist[code] = {"word": r["word"], "confidence": float(r["confidence"]), "source": r["source"]}
            elif mode == "blacklist":
                blacklist[code] = True
            elif mode == "domain" and r["word"]:
                domain_terms[code] = {"word": r["word"], "confidence": float(r["confidence"]), "source": r["source"]}
                pin_words[code] = r["word"]
            elif mode == "pin" and r["word"]:
                pin_words[code] = r["word"]

        # Active L2 rules: strictly 1-char single characters!
        l2_rules: dict[str, dict[str, Any]] = {}
        for r in self.storage.list_l2_rules():
            if r["status"] == "active" and len(r["word"]) == 1 and r["trigger_code"] not in blacklist:
                l2_rules[r["rule_key"]] = {
                    "word": r["word"],
                    "confidence": float(r["confidence"]),
                    "source": r["source"],
                }

        by_code: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in self.storage.get_all_word_stats():
            by_code[row["code"]].append(row)

        word_stats: dict[str, dict[str, Any]] = {}
        english_habits: dict[str, dict[str, Any]] = {}
        for code, entries in by_code.items():
            total = sum(e["commits"] for e in entries)
            if total <= 0:
                continue
            best = max(
                entries,
                key=lambda e: (
                    e["commits"] + e["auto_accepts"] * 1.5 + int(e.get("streak") or 0) * 0.8 - e["auto_rejects"] * 3.0,
                    e["last_seen"],
                ),
            )
            streak = int(best.get("streak") or 0)
            pos = best["commits"] + best["auto_accepts"] * 1.5 + streak * 0.8
            neg = best["auto_rejects"] * 3.5 + (total - best["commits"]) * 1.2
            conf = round(max(0.05, min(0.99, (pos + 0.5) / (pos + neg + 1.0))), 4)
            is_en = bool(EN_WORD_RE.fullmatch(best["word"]))
            if is_en and best["commits"] >= 2 and best["auto_rejects"] == 0:
                low_c = code.lower()
                english_habits[low_c] = {
                    "word": best["word"],
                    "commits": best["commits"],
                    "confidence": conf,
                }
                if low_c not in pin_words:
                    pin_words[low_c] = best["word"]
            word_stats[code] = {
                "word": best["word"],
                "confidence": conf,
                "auto_commit": False,
                "candidates": [{"word": e["word"], "commits": e["commits"]}
                               for e in sorted(entries, key=lambda r: -r["commits"])[:6]],
                "commits": best["commits"],
                "streak": streak,
            }

        # Active L6 / L8 non-decomposable 3-char / 4-char rules + prefix exemption map
        l68_rules: dict[str, dict[str, Any]] = {}
        l68_prefixes: dict[str, bool] = {}
        for r in self.storage.list_l68_rules():
            c = r["code"]
            if c in blacklist:
                continue
            l68_rules[c] = {
                "word": r["word"],
                "level": r["level"],
                "confidence": float(r["confidence"]),
                "source": r["source"],
            }
            if len(c) >= 6:
                l68_prefixes[c[:4]] = True
                l68_prefixes[c[:5]] = True
            if len(c) == 8:
                l68_prefixes[c[:6]] = True
                l68_prefixes[c[:7]] = True

        typo_map: dict[str, dict[str, Any]] = {}
        for t in self.storage.list_typos():
            if t["enabled"]:
                item = {
                    "word": t["word"],
                    "correct_code": t["correct_code"],
                    "confidence": float(t["confidence"]),
                    "auto_commit": False,
                    "occurrences": t["occurrences"],
                }
                group = typo_map.setdefault(t["wrong_code"], {**item, "candidates": []})
                group["candidates"].append(item)

        # Personal double-pinyin key confusion pairs (activated on 1st confirmed slip since #2 never steals #1)
        key_confusions: dict[str, int] = {}
        for kc in self.storage.list_key_confusions(min_hits=1):
            key_confusions[f"{kc['pos_role']}:{kc['wrong_key']}>{kc['right_key']}"] = int(kc["hits"])

        # Layer 1 & Layer 2 Single-Char Push (单字顶功 + 碰撞前缀保护 + 伪词拆解)
        sp_data = self._compute_single_push_data(
            settings,
            by_code,
            l4_whitelist,
            domain_terms,
            pin_words,
            l68_rules,
            blacklist,
        )

        lua_settings = {
            k: settings[k]
            for k in (
                "enabled",
                "l4_auto_commit",
                "l4_unique_auto_commit",
                "l2_auto_commit",
                "l68_auto_commit",
                "auto_push_5th_key",
                "single_push_enabled",
                "pseudo_split_enabled",
                "auto_commit_threshold",
                "auto_commit_typo",
                "semantic_typo_enabled",
                "local_ai_enabled",
                "local_predict_l2",
                "local_predict_l4",
                "undo_window_sec",
                "show_ai_badge",
            )
            if k in settings
        }

        scoring = self.conditional_enabled and settings["local_ai_enabled"]
        lua_settings["conditional_enabled"] = bool(scoring and settings["local_predict_l4"])
        lua_settings["conditional_chars"] = bool(scoring and settings["local_predict_l2"])
        self._version += 1
        return {
            "version": self._version,
            "settings": lua_settings,
            "l4_whitelist": l4_whitelist,
            "l2_rules": l2_rules,
            "l68_rules": l68_rules,
            "l68_prefixes": l68_prefixes,
            "blacklist": blacklist,
            "domain_terms": domain_terms,
            "english_habits": english_habits,
            "pin_words": pin_words,
            "word_stats": word_stats,
            "pair_preferences": (feedback.pair_preferences(self.storage.choices(256), word_stats)
                                 if any(len(c)==8 for c in word_stats) else {}),
            "typo_map": typo_map,
            "key_confusions": key_confusions,
            "single_push_map": sp_data["single_push_map"],
            "single_push_exemptions": sp_data["single_push_exemptions"],
            "pseudo_split_map": sp_data["pseudo_split_map"],
            "tail_prefixes3": sp_data["tail_prefixes3"],
        }

    def _compute_single_push_data(
        self,
        settings: dict[str, Any],
        by_code: dict[str, list[dict[str, Any]]],
        l4_whitelist: dict[str, Any],
        domain_terms: dict[str, Any],
        pin_words: dict[str, str],
        l68_rules: dict[str, Any],
        blacklist: dict[str, bool],
    ) -> dict[str, Any]:
        min_commits = max(4, int(settings.get("single_push_min_commits", 4)))
        min_ratio = max(0.80, float(settings.get("single_push_min_ratio", 0.80)))

        manual_rules = {r["code"]: r for r in self.storage.list_single_push_rules()}
        pseudo_rows = self.storage.list_pseudo_splits()
        pseudo_split_map: dict[str, dict[str, Any]] = {
            r["code4"]: {"head_word": r["head_word"], "hits": int(r["hits"])} for r in pseudo_rows
        }

        # Aggregate 2-key single-char commits vs ALL 3/4/6/8-key multi-char words starting with the same 2 keys!
        single_best: dict[str, tuple[str, int]] = {}
        word_prefix_commits: dict[str, int] = defaultdict(int)
        tail_prefixes3: dict[str, bool] = {}
        auto_exemptions: dict[str, bool] = {}

        for code, entries in by_code.items():
            if len(code) == 2 and code.isalpha():
                zh_singles = [
                    e for e in entries if len(e["word"]) == 1 and not EN_WORD_RE.fullmatch(e["word"]) and e["auto_rejects"] == 0
                ]
                if zh_singles:
                    best = max(zh_singles, key=lambda e: (e["commits"], e["last_seen"]))
                    single_best[code] = (best["word"], int(best["commits"]))
            elif len(code) >= 3 and code.isalpha():
                if code in pseudo_split_map:
                    continue
                zh_words = [
                    e for e in entries if len(e["word"]) >= 2 and not EN_WORD_RE.fullmatch(e["word"]) and e["auto_rejects"] == 0
                ]
                if zh_words:
                    tot_multi = sum(int(e["commits"]) for e in zh_words)
                    if tot_multi > 0:
                        word_prefix_commits[code[:2]] += tot_multi
                        auto_exemptions[code[:3]] = True
                        tail_prefixes3[code[:3]] = True

        for d in (l4_whitelist, domain_terms, pin_words):
            for c in d.keys():
                if len(c) == 4 and c.isalpha() and c not in pseudo_split_map:
                    auto_exemptions[c[:3]] = True
                    tail_prefixes3[c[:3]] = True
        for c in l68_rules.keys():
            if len(c) >= 6 and c.isalpha():
                auto_exemptions[c[:3]] = True
                tail_prefixes3[c[:3]] = True

        explicit_exemptions = self.storage.list_single_push_exemptions()
        for ex in explicit_exemptions:
            auto_exemptions[ex["prefix3"]] = True

        single_push_map: dict[str, dict[str, Any]] = {}
        overview: list[dict[str, Any]] = []
        all_c2 = set(single_best.keys()) | set(manual_rules.keys())
        for c2 in sorted(all_c2):
            if c2 in blacklist:
                continue
            man = manual_rules.get(c2)
            sw, scnt = single_best.get(c2, ("", 0))
            wcnt = int(word_prefix_commits.get(c2, 0))
            ratio = round(scnt / (scnt + wcnt), 3) if (scnt + wcnt) > 0 else (1.0 if man and man["mode"] == "allow" else 0.0)
            prefixes = sorted(p for p in auto_exemptions.keys() if p.startswith(c2))

            if man and man["mode"] == "block":
                overview.append(
                    {
                        "code": c2,
                        "word": man["word"] or sw,
                        "commits": scnt,
                        "word_collisions": wcnt,
                        "ratio": ratio,
                        "active": False,
                        "mode": "block",
                        "source": man["source"],
                        "exemptions": prefixes[:8],
                    }
                )
                continue

            if man and man["mode"] == "allow" and man["word"]:
                single_push_map[c2] = {"word": man["word"], "ratio": ratio, "commits": scnt, "source": "user"}
                overview.append(
                    {
                        "code": c2,
                        "word": man["word"],
                        "commits": scnt,
                        "word_collisions": wcnt,
                        "ratio": ratio,
                        "active": True,
                        "mode": "allow",
                        "source": man["source"],
                        "exemptions": prefixes[:8],
                    }
                )
            elif sw and (sw in AUTO_SINGLE_PUSH_CHARS) and scnt >= min_commits and ratio >= min_ratio:
                single_push_map[c2] = {"word": sw, "ratio": ratio, "commits": scnt, "source": "auto"}
                overview.append(
                    {
                        "code": c2,
                        "word": sw,
                        "commits": scnt,
                        "word_collisions": wcnt,
                        "ratio": ratio,
                        "active": True,
                        "mode": "auto",
                        "source": "auto",
                        "exemptions": prefixes[:8],
                    }
                )

        overview.sort(key=lambda x: (not x["active"], -x["commits"], -x["ratio"], x["code"]))
        return {
            "single_push_map": single_push_map,
            "single_push_exemptions": auto_exemptions,
            "pseudo_split_map": pseudo_split_map,
            "tail_prefixes3": tail_prefixes3,
            "overview": overview,
        }

    def list_single_push_overview(self) -> list[dict[str, Any]]:
        settings = self.storage.get_settings()
        by_code: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in self.storage.get_all_word_stats():
            by_code[row["code"]].append(row)
        l4_wl, dom, pin, bl = {}, {}, {}, {}
        for r in self.storage.list_l4_rules():
            if r["mode"] == "whitelist":
                l4_wl[r["code"]] = r
            elif r["mode"] == "domain":
                dom[r["code"]] = r
            elif r["mode"] == "pin":
                pin[r["code"]] = r["word"]
            elif r["mode"] == "blacklist":
                bl[r["code"]] = True
        l68 = {r["code"]: r for r in self.storage.list_l68_rules()}
        return self._compute_single_push_data(settings, by_code, l4_wl, dom, pin, l68, bl)["overview"]

    def export_lua(self, *, rebuild: bool = False) -> dict[str, Any]:
        """Publish a compatible snapshot and a bounded fast path for warm Lua sessions."""
        with self._export_lock:
            policy = self.build_policy()
            last = self._published
            if (not rebuild and last is not None and
                    all(value == last.get(name) for name, value in policy.items() if name != "version")
                    and (self.data_dir / "policy_cache.lua").is_file()
                    and (self.data_dir / "policy_version.txt").is_file()):
                policy["version"] = last["version"]
                return policy

            # Clear the chain on reset/maintenance. A reader that missed the window
            # can always open the complete, version-matched snapshot instead.
            history = []
            if last is not None and not rebuild:
                delta = _policy_delta(last, policy)
                if delta:
                    history = [*self._deltas[-11:], delta]
                    while sum(map(len, history)) > MAX_DELTA_BYTES:
                        history.pop(0)

            snapshot = "-- Generated by RimeFlow\nreturn " + to_lua_value(policy) + "\n"
            # Publish the marker last. On a sharing violation the previous marker
            # remains authoritative, and a retry must repair even a reverted edit.
            self._published = None
            self._replace("policy_cache.lua", snapshot.encode("utf-8"))
            self._replace("policy_changes.dat", b"".join(history))
            self._replace("policy_version.txt", str(policy["version"]).encode("ascii"))
            self._deltas = history
            self._published = policy
            return policy

    def _replace(self, name: str, payload: bytes) -> None:
        tmp = self.data_dir / (name + ".tmp")
        tmp.write_bytes(payload)
        os.replace(tmp, self.data_dir / name)
        warm_file(self.data_dir / name)

    def export_slim_rime_dict(self, target_dir: Path | None = None) -> dict[str, Any]:
        """
        Generate a personal Rime dictionary (zrm_flow_personal.dict.yaml) + slim umbrella dict
        (rime_ice_slim.dict.yaml) importing ONLY 8105 + base + personal words (dropping 350k+ unused ext/tencent words!).
        """
        out_dir = target_dir or self.data_dir
        out_dir.mkdir(parents=True, exist_ok=True)
        char_py = load_char_pinyin()

        def to_full_pinyin(word: str) -> str:
            pys = []
            for ch in word:
                r = char_py.get(ch)
                if not r:
                    return ""
                pys.append(r[0])
            return " ".join(pys)

        # Gather all actively used words from word_stats + L4 + domain + L68
        entries: dict[str, int] = {}
        for r in self.storage.get_all_word_stats():
            if r["commits"] >= 1 and r["auto_rejects"] == 0:
                entries[r["word"]] = max(entries.get(r["word"], 0), int(r["commits"]) * 100 + 500)
        for r in self.storage.list_l4_rules():
            if r["mode"] in ("whitelist", "domain", "pin") and r["word"]:
                entries[r["word"]] = max(entries.get(r["word"], 0), 3000)
        for r in self.storage.list_l68_rules():
            entries[r["word"]] = max(entries.get(r["word"], 0), 3500)

        personal_lines = [
            "# Rime personal dictionary exported by zrm-flow",
            "---",
            "name: zrm_flow_personal",
            f'version: "{time.strftime("%Y.%m.%d")}"',
            "sort: by_weight",
            "...",
            "",
        ]
        exported_count = 0
        for w, weight in sorted(entries.items(), key=lambda kv: -kv[1]):
            py = to_full_pinyin(w)
            if py:
                personal_lines.append(f"{w}\t{py}\t{weight}")
                exported_count += 1

        personal_path = out_dir / "zrm_flow_personal.dict.yaml"
        personal_path.write_text("\n".join(personal_lines) + "\n", encoding="utf-8")

        slim_lines = [
            "# 个人精简词库：保留 8105 单字 + base 基础词 + 个人常用词（剔除 35 万+ 长期未用的 ext/tencent 扩展词）",
            "---",
            "name: rime_ice_slim",
            f'version: "{time.strftime("%Y.%m.%d")}"',
            "sort: by_weight",
            "import_tables:",
            "  - cn_dicts/8105",
            "  - cn_dicts/base",
            "  - zrm_flow_personal",
            "...",
            "",
        ]
        slim_path = out_dir / "rime_ice_slim.dict.yaml"
        slim_path.write_text("\n".join(slim_lines) + "\n", encoding="utf-8")
        return {
            "ok": True,
            "exported_words": exported_count,
            "personal_dict": str(personal_path),
            "slim_dict": str(slim_path),
        }

    def confirm_choices(self) -> bool:
        """Confirm the active draft before an explicit boundary clears its spans."""
        snap = self.tracker.snapshot()
        if not snap["learnable"] or not self.tracker.choices:
            return False
        return feedback.finalize(self.storage, self.tracker.choices, snap["text"],
            lambda pair: self.ingest_event({"type":"correction_pair",**pair},defer_export=True))

    def ingest_event(self, event: dict[str, Any], *, defer_export: bool = False) -> bool:
        """Persist only observations from this focus, using the state before the decision."""
        etype = str(event.get("type", ""))
        snap = self.tracker.snapshot()
        if not etype or event.get("scope", snap["scope"]) != snap["scope"]:
            return False
        if event.get("sensitive") or etype == "position_unknown":
            self.tracker.invalidate_position()
            return False
        if etype == "sentence_boundary":
            ch = str(event.get("char", "\n"))
            changed = ch in SENTENCE_END_CHARS and self.confirm_choices()
            self.tracker.append_punct(ch)
            if changed and not defer_export:
                self.export_lua()
            return changed
        if etype in {"editorial_backspace", "implicit_backspace", "raw_backspace"}:
            self.tracker.on_backspace(max(1, min(256, int(event.get("count", 1)))))
            return False
        if not snap["learnable"]:
            return False
        dirty = False
        if etype == "correction_pair":
            wc, rc = (str(event.get(k, "")).strip().lower() for k in ("wrong_code", "right_code"))
            ww, rw = (str(event.get(k, "")).strip() for k in ("wrong_word", "right_word"))
            if len(wc) == 2 and len(rc) == 4 and rc.startswith(wc) and len(rw) == 2:
                self.storage.record_single_push_exemption(rc[:3], "retype_learned")
                dirty = True
            elif len(wc) == 4 and len(rc) == 2 and wc.startswith(rc) and len(rw) == 1:
                self.storage.record_pseudo_split(wc, rw, "retype_learned")
                self.storage.penalize_accidental_word_stat(wc, ww)
                dirty = True
            elif is_slip(wc, rc) and 2 * len(rw) == len(rc):
                self.storage.upsert_typo(wc, rc, rw, confidence=0.86, source="learned")
                self.storage.learn_key_confusions_from_pair(wc, rc)
                dirty = True
        elif etype in {"auto_push", "manual_select", "manual_commit", "semantic_typo_pick"}:
            word = str(event.get("committed", "")).strip()
            raw = str(event.get("code") or event.get("wrong_code") or "").lower()
            if not word or not raw:
                return False
            rank = event.get("selected_index", -1)
            if type(rank) is not int or rank < 0:
                rank = -1
            logged = dict(event, context_before=snap["last_word"], context_window=snap["prompt_context"],
                          selected_index=rank, raw_code=raw, scene=snap["scene"])
            self.storage.log_raw_event(etype, logged)
            if event.get("choice_id"):
                # V2.1 observations stay provisional until an actual boundary.
                # Legacy replays that have no decision identifier remain readable.
                feedback.observe(self.tracker.choices, snap, logged)
                self.tracker.append_word(word, code=raw)
                return False
            code = raw
            if etype == "semantic_typo_pick":
                code = str(event.get("correct_code", "")).lower()
                if is_slip(raw, code) and 2 * len(word) == len(code):
                    self.storage.upsert_typo(raw, code, word, confidence=0.88, source="semantic_typo")
                    self.storage.learn_key_confusions_from_pair(raw, code)
                    dirty = True
                else:
                    rank = -1
            if len(code) == 2 * len(word) and not word.isascii():
                code = canonical(code)
            self.storage.record_normal_commit(code, word, selected_index=rank, was_push=etype=="auto_push",
                                              no_num=logged.get("selected_key") in ("u","i"),
                                              context_before=snap["last_word"], clause=snap["text"])
            self.tracker.append_word(word, code=code)
            dirty = dirty or (etype != "auto_push" and rank >= 0)
        if dirty and not defer_export:
            self.export_lua()
        return dirty
