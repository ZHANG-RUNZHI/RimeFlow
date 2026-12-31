r"""
L2 (single-char) / L4 (2-char) Policy Compiler & Event Router for zrm-flow.
Atomically exports %LOCALAPPDATA%\zrm-flow\policy_cache.lua for Rime Lua hot-reloading.
"""

from __future__ import annotations

import os
import re
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

from core.context_tracker import SentenceTracker
from core.graph import PersonalGraph
from core.storage import FlowStorage, default_data_dir
from core.zrm_codec import load_char_pinyin

EN_WORD_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{1,23}$")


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
        self._version = int(time.time() * 1000)

    def build_policy(self) -> dict[str, Any]:
        settings = self.storage.get_settings()
        threshold = float(settings.get("auto_commit_threshold", 0.90))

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
            can_auto = (
                len(code) == 4
                and len(best["word"]) == 2
                and (not is_en)
                and code not in blacklist
                and best["commits"] >= 3
                and (
                    (best["auto_rejects"] == 0 and conf >= threshold)
                    or (streak >= 3 and best["auto_rejects"] <= 1 and conf >= max(0.82, threshold - 0.05))
                )
            )
            if code not in pin_words and best["non_top1"] >= 2 and (best["commits"] / total) >= 0.65:
                pin_words[code] = best["word"]
            word_stats[code] = {
                "word": best["word"],
                "confidence": conf,
                "auto_commit": can_auto,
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
            if len(c) == 8:
                l68_prefixes[c[:6]] = True

        typo_map: dict[str, dict[str, Any]] = {}
        for t in self.storage.list_typos():
            if t["enabled"]:
                typo_map[t["wrong_code"]] = {
                    "word": t["word"],
                    "correct_code": t["correct_code"],
                    "confidence": float(t["confidence"]),
                    "auto_commit": bool(t["auto_commit"]),
                }

        # Personal double-pinyin key confusion pairs (activated once confirmed >= 2 times)
        key_confusions: dict[str, int] = {}
        for kc in self.storage.list_key_confusions(min_hits=2):
            key_confusions[f"{kc['pos_role']}:{kc['wrong_key']}>{kc['right_key']}"] = int(kc["hits"])

        lua_settings = {
            k: settings[k]
            for k in (
                "enabled",
                "l4_auto_commit",
                "l4_unique_auto_commit",
                "l2_auto_commit",
                "l68_auto_commit",
                "auto_push_5th_key",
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
            "typo_map": typo_map,
            "key_confusions": key_confusions,
        }

    def export_lua(self) -> dict[str, Any]:
        policy = self.build_policy()
        content = (
            "-- Auto-generated by zrm-flow.\n"
            f"-- Updated {time.strftime('%Y-%m-%d %H:%M:%S')}\n"
            "return " + to_lua_value(policy, 0) + "\n"
        )
        lua_tmp = self.data_dir / "policy_cache.lua.tmp"
        lua_dst = self.data_dir / "policy_cache.lua"
        ver_tmp = self.data_dir / "policy_version.txt.tmp"
        ver_dst = self.data_dir / "policy_version.txt"

        lua_tmp.write_text(content, encoding="utf-8")
        os.replace(lua_tmp, lua_dst)
        ver_tmp.write_text(str(policy["version"]), encoding="utf-8")
        os.replace(ver_tmp, ver_dst)
        return policy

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

    def ingest_event(self, event: dict[str, Any]) -> bool:
        etype = str(event.get("type", ""))
        if not etype:
            return False
        self.storage.log_raw_event(etype, event)
        dirty = False

        snap = self.tracker.snapshot()

        if etype == "auto_commit":
            word = str(event.get("committed", ""))
            code = str(event.get("full_code") or event.get("trigger_code") or event.get("code", ""))
            self.storage.record_auto_commit(
                event_id=str(event.get("event_id") or f"ev_{int(time.time()*1000)}"),
                level=str(event.get("level", "L4")),
                trigger_code=str(event.get("trigger_code") or code),
                full_code=code,
                committed=word,
                candidates=list(event.get("candidates") or []),
                context_before=str(event.get("context_before") or snap["last_word"]),
                sentence_before=snap["text"],
                scene=snap["scene"],
                reason=str(event.get("reason", "")),
                confidence=float(event.get("confidence", 0.95)),
            )
            self.tracker.append_word(word, code=code)
            dirty = True

        elif etype == "implicit_positive":
            ev_id = str(event.get("event_id", ""))
            if ev_id:
                self.storage.apply_verdict(ev_id, "approved", "implicit")
                dirty = True

        elif etype == "explicit_undo_replace":
            ev_id = str(event.get("event_id", ""))
            wrong = str(event.get("wrong_text", ""))
            right = str(event.get("right_text", ""))
            code = str(event.get("full_code", ""))
            rank = int(event.get("picked_rank", 2))
            if ev_id:
                self.storage.apply_verdict(ev_id, "rejected", "hotkey_u" if rank == 2 else "hotkey_i", right)
            if wrong and right:
                self.tracker.replace_last_word(wrong, right)
            dirty = True

        elif etype == "explicit_undo_normal4":
            ev_id = str(event.get("event_id", ""))
            wrong = str(event.get("wrong_text", ""))
            ctx = str(event.get("context_before", ""))
            if ev_id:
                self.storage.apply_verdict(ev_id, "rejected", "hotkey_v")
            if wrong:
                self.tracker.on_backspace(len(wrong))
                if ctx:
                    self.graph.penalize_edge(ctx, wrong, "seq", penalty=0.8)
            dirty = True

        elif etype in ("editorial_backspace", "implicit_backspace"):
            # Ordinary Backspace = user rephrasing / editorial deletion -> ZERO penalty to rules or graph!
            ev_id = str(event.get("event_id", ""))
            if ev_id:
                self.storage.mark_auto_commit_edited(ev_id, "backspace")
            self.tracker.on_backspace(1)

        elif etype == "sentence_boundary":
            ch = str(event.get("char", "\n"))
            self.tracker.append_punct(ch)

        elif etype == "raw_backspace":
            self.tracker.on_backspace(int(event.get("count", 1)))

        elif etype == "correction_pair":
            wc = str(event.get("wrong_code", "")).strip().lower()
            rc = str(event.get("right_code", "")).strip().lower()
            ww = str(event.get("wrong_word", "")).strip()
            rw = str(event.get("right_word", "")).strip()
            ev_id = str(event.get("event_id", ""))
            # Only treat backspace as an IME error if the user immediately re-typed the EXACT SAME code
            # and picked a DIFFERENT word (true homophone mismatch, NOT rephrasing a sentence!)
            if ev_id and wc and wc == rc and ww and rw and ww != rw:
                self.storage.apply_verdict(ev_id, "rejected", "same_code_reselect", rw)
                dirty = True
            elif len(wc) == 4 and len(rc) == 4 and wc != rc and rw and sum(a != b for a, b in zip(wc, rc)) <= 2:
                self.storage.upsert_typo(wc, rc, rw, confidence=0.86, auto_commit=False, source="learned")
                self.storage.learn_key_confusions_from_pair(wc, rc)
                dirty = True

        elif etype == "semantic_typo_pick":
            wc = str(event.get("wrong_code", "")).strip().lower()
            rc = str(event.get("correct_code", "")).strip().lower()
            word = str(event.get("committed", "")).strip()
            ctx_before = str(event.get("context_before") or snap["last_word"])
            if len(wc) == 4 and len(rc) == 4 and wc != rc and word:
                self.storage.upsert_typo(wc, rc, word, confidence=0.88, auto_commit=False, source="semantic_typo")
                self.storage.learn_key_confusions_from_pair(wc, rc)
                self.storage.record_normal_commit(
                    code=rc,
                    word=word,
                    selected_index=1,
                    was_push=False,
                    no_num=True,
                    context_before=ctx_before,
                )
                self.tracker.append_word(word, code=rc)
                dirty = True

        elif etype in ("auto_push", "manual_select", "manual_commit"):
            word = str(event.get("committed", ""))
            code = str(event.get("code", ""))
            ctx_before = str(event.get("context_before") or snap["last_word"])
            self.storage.record_normal_commit(
                code=code,
                word=word,
                selected_index=int(event.get("selected_index", 0)),
                was_push=(etype == "auto_push"),
                no_num=(etype == "manual_select"),
                context_before=ctx_before,
            )
            if word:
                self.tracker.append_word(word, code=code)
            dirty = True

        if dirty:
            self.export_lua()
        return dirty
