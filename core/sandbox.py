"""
Interactive Sandbox for zrm-flow:
- Strict 2-key = 1-char (L2), 4-key = 2-char (L4) rhythm
- Connected directly to SentenceTracker + PersonalGraph + LocalAIPredictor
- Supports simulated scene switch & mouse-click send so users can test full sentence segmentation & graph diffusion live
"""

from __future__ import annotations

import re
import time
from collections import defaultdict
from typing import Any

from core.context_tracker import SentenceTracker
from core.local_ai import LocalAIPredictor
from core.policy import PolicyCompiler
from core.storage import FlowStorage
from core.zrm_codec import load_initial_chars, load_syllable_chars, pinyin_phrase_to_zrm

QWERTY_ADJ: dict[str, str] = {
    "q": "was", "w": "qeasd", "e": "wrsdf", "r": "etdfg", "t": "ryfgh",
    "y": "tughj", "u": "yihjk", "i": "uojkl", "o": "ipkl", "p": "ol",
    "a": "qwszx", "s": "qweadzxc", "d": "wersfxcv", "f": "ertdgcvb", "g": "rtyfhvbn",
    "h": "tyugjbnm", "j": "yuihknm", "k": "uiojlm", "l": "iopk",
    "z": "asx", "x": "zsdc", "c": "xdfv", "v": "cfgb", "b": "vghn", "n": "bhjm", "m": "njk",
}

ZRM_NASAL_FINAL: dict[str, str] = {
    "f": "g", "g": "f",
    "j": "h", "h": "j",
    "b": "y", "y": "bs", "s": "y",
    "m": "d", "r": "d", "d": "mr",
}


def _match_typo_4(typed: str, target: str, key_confusions: dict[str, int] | None) -> tuple[bool, float, str]:
    if len(typed) != 4 or len(target) != 4 or typed == target:
        return False, 0.0, ""
    diffs = [i for i in range(4) if typed[i] != target[i]]
    if len(diffs) == 1:
        idx = diffs[0]
        wc, rc = typed[idx], target[idx]
        role = "initial" if (idx % 2 == 0) else "final"
        if key_confusions and f"{role}:{wc}>{rc}" in key_confusions:
            return True, 2.0, "personal_key"
        if rc in QWERTY_ADJ.get(wc, ""):
            return True, 1.0, "qwerty_adj"
        if role == "final" and rc in ZRM_NASAL_FINAL.get(wc, ""):
            return True, 0.95, "zrm_nasal"
        return False, 0.0, ""
    if len(diffs) == 2 and diffs[1] == diffs[0] + 1:
        i, j = diffs[0], diffs[1]
        if typed[i] == target[j] and typed[j] == target[i]:
            return True, 1.25, "transpose"
    return False, 0.0, ""

RAW_PHRASES: list[tuple[str, list[str]]] = [
    ("ni hao", ["你好", "拟好"]),
    ("ni de", ["你的", "泥的"]),
    ("wo de", ["我的", "握的"]),
    ("ta de", ["他的", "她的", "它的"]),
    ("de dao", ["得到", "德道"]),
    ("xia yu", ["下雨", "夏雨"]),
    ("wai mian", ["外面"]),
    ("bu xiang", ["不想", "步想"]),
    ("chu men", ["出门", "初门", "除门"]),
    ("dai san", ["带伞", "代散"]),
    ("da che", ["打车", "大车"]),
    ("shang ban", ["上班", "上版"]),
    ("shi zai", ["实在", "是在", "时在"]),
    ("gan ga", ["尴尬"]),
    ("jiu jie", ["纠结"]),
    ("li pu", ["离谱"]),
    ("gan ma", ["干嘛"]),
    ("shen me", ["什么", "神么"]),
    ("wo men", ["我们", "握门"]),
    ("suo yi", ["所以", "锁意"]),
    ("ke yi", ["可以", "刻意", "可疑"]),
    ("mei you", ["没有", "煤油"]),
    ("shou ji", ["手机", "收集", "首级"]),
    ("dian nao", ["电脑"]),
    ("jin tian", ["今天"]),
    ("ming tian", ["明天"]),
    ("wan shang", ["晚上"]),
    ("xie xie", ["谢谢", "写写"]),
    ("tian qi", ["天气", "天启", "添气"]),
    ("gong zuo", ["工作", "公作", "攻做"]),
    ("shi jian", ["时间", "实践", "事件", "世间", "四件", "死健"]),
    ("shi qing", ["事情", "私情", "诗情"]),
    ("zhi dao", ["知道", "指导", "直道"]),
    ("chi fan", ["吃饭", "次翻", "辞范"]),
    ("shu fu", ["舒服", "束缚", "叔父"]),
    ("kai shi", ["开始", "考试", "开市"]),
    ("wen ti", ["问题", "文体", "温体"]),
    ("fang fa", ["方法", "分发", "奋发"]),
    ("xi huan", ["喜欢", "细缓"]),
    ("zhe ge", ["这个"]),
    ("na ge", ["那个"]),
    ("yi ge", ["一个"]),
    ("hao de", ["好的"]),
    ("shi de", ["是的", "使得", "似的"]),
    ("bu shi", ["不是", "不时"]),
    ("dan shi", ["但是"]),
    ("ru guo", ["如果"]),
    ("yi jing", ["已经"]),
    ("xian zai", ["现在"]),
    ("jue de", ["觉得"]),
    ("gan jue", ["感觉"]),
    ("zhi jie", ["直接", "字节"]),
    ("qi shi", ["其实", "骑士"]),
    ("jia gou", ["架构", "加购", "假构"]),
    ("suan fa", ["算法", "算发"]),
    ("dai ma", ["代码", "带吗"]),
    ("jie kou", ["接口", "借口", "街口"]),
    ("xing neng", ["性能", "星能"]),
    ("mo xing", ["模型", "魔星"]),
    ("tai niu", ["太牛"]),
    ("zhen de", ["真的", "针的"]),
    ("shu ru", ["输入", "属入"]),
    ("shu ju", ["数据"]),
    ("cheng xu", ["程序"]),
    ("zen me", ["怎么"]),
    ("hao yong", ["好用"]),
    ("hen hao", ["很好"]),
    ("bu cuo", ["不错"]),
    # Non-decomposable 3-char / 4-char idioms (L6 / L8)
    ("wei shen me", ["为什么"]),
    ("mei guan xi", ["没关系"]),
    ("mei ban fa", ["没办法"]),
    ("luan qi ba zao", ["乱七八糟"]),
    ("yi ta hu tu", ["一塌糊涂"]),
]


def _build_dict() -> dict[str, list[str]]:
    out: dict[str, list[str]] = defaultdict(list)
    for py, words in RAW_PHRASES:
        c = pinyin_phrase_to_zrm(py)
        for w in words:
            if w not in out[c]:
                out[c].append(w)
    return dict(out)


PHRASE_DICT = _build_dict()


class FlowSandbox:
    def __init__(
        self,
        storage: FlowStorage,
        policy: PolicyCompiler,
        local_ai: LocalAIPredictor,
        tracker: SentenceTracker,
    ) -> None:
        self.storage = storage
        self.policy = policy
        self.local_ai = local_ai
        self.tracker = tracker
        self.reset()

    def reset(self) -> dict[str, Any]:
        self.committed_text = ""
        self.composing = ""
        self.page = 0
        self.last_auto_commit: dict[str, Any] | None = None
        self.normal_4key_lock = False
        self.pending_correction: dict[str, Any] | None = None
        self.last_action = "就绪"
        self.tracker.flush_to_staging("reset")
        self._seq = 0
        return self.snapshot()

    def mouse_send(self) -> dict[str, Any]:
        staged = self.tracker.flush_to_staging("mouse_click")
        self.composing = ""
        self.normal_4key_lock = False
        self.last_auto_commit = None
        if staged:
            self.committed_text += "  [已发送]\n"
            self.last_action = f"已加入待整理列表：「{staged['text']}」"
            self._trigger_live_predict()
        else:
            self.last_action = "当前句为空"
        return self.snapshot()

    def _next_id(self) -> str:
        self._seq += 1
        return f"sb_{int(time.time()*1000)}_{self._seq}"

    def _lookup(self, code: str, pol: dict[str, Any]) -> list[dict[str, Any]]:
        cands: list[dict[str, Any]] = []
        seen: set[str] = set()
        cfg = pol.get("settings", {})

        dt = (pol.get("domain_terms") or {}).get(code)
        if dt and dt.get("word"):
            cands.append({"text": dt["word"], "comment": "专业", "type": "domain", "full_match": True})
            seen.add(dt["word"])

        tp = (pol.get("typo_map") or {}).get(code)
        if tp and tp.get("word") and tp.get("auto_commit") and tp["word"] not in seen:
            cands.append({"text": tp["word"], "comment": "纠错", "type": "ai_typo", "full_match": True})
            seen.add(tp["word"])

        for w in PHRASE_DICT.get(code, []):
            if w not in seen:
                cands.append({"text": w, "comment": "", "type": "dict", "full_match": True})
                seen.add(w)

        syl = load_syllable_chars()
        if len(code) == 1:
            for ch in load_initial_chars().get(code, []):
                if ch not in seen:
                    cands.append({"text": ch, "comment": "", "type": "dict", "full_match": True})
                    seen.add(ch)
        elif len(code) == 2:
            for ch in syl.get(code, []):
                if ch not in seen:
                    cands.append({"text": ch, "comment": "", "type": "dict", "full_match": True})
                    seen.add(ch)
        elif len(code) == 4:
            c1s, c2s = syl.get(code[:2], []), syl.get(code[2:], [])
            if c1s and c2s:
                comp = c1s[0] + c2s[0]
                if comp not in seen:
                    cands.append({"text": comp, "comment": "组词", "type": "composed", "full_match": True})
                    seen.add(comp)
            for ch in c1s[:3]:
                if ch not in seen:
                    cands.append({"text": ch, "comment": "单字", "type": "partial", "full_match": False})
                    seen.add(ch)

        if not self.normal_4key_lock:
            target, badge = None, ""
            live = self.local_ai.get_current() if cfg.get("local_ai_enabled", True) else None
            if live and len(code) == 4 and code in (live.get("l4_by_code") or {}):
                lp = live["l4_by_code"][code]
                target = lp.get("word")
                badge = f"图谱/AI {int(lp.get('confidence', 0)*100)}%"
                if target and target not in seen:
                    cands.insert(0, {"text": target, "comment": badge, "type": "l4_live", "full_match": True})
                    return cands
            elif code in (pol.get("pin_words") or {}):
                target, badge = pol["pin_words"][code], "记忆"
            elif code in (pol.get("l4_whitelist") or {}) and pol["l4_whitelist"][code].get("word"):
                target, badge = pol["l4_whitelist"][code]["word"], "直出"
            elif code in (pol.get("word_stats") or {}) and pol["word_stats"][code].get("confidence", 0) >= 0.78:
                target, badge = pol["word_stats"][code]["word"], "习惯"

            if target:
                for idx, it in enumerate(cands):
                    if it["text"] == target:
                        p = cands.pop(idx)
                        if cfg.get("show_ai_badge", True) and not p["comment"]:
                            p["comment"] = badge
                        cands.insert(0, p)
                        break

            # Semantic double-pinyin typo candidate right below candidate #1 (position #2 = u key, never steals #1!)
            if len(code) == 4 and cfg.get("semantic_typo_enabled", True):
                sem = self._find_semantic_typo(code, pol, live)
                if sem:
                    sw, scode, from_live, is_pk = sem
                    if cands and cands[0]["text"] != sw:
                        first_is_full_2char = (len(cands[0]["text"]) == 2 and cands[0]["full_match"] and cands[0]["type"] in ("dict", "domain", "l4_live"))
                        first_ws = (pol.get("word_stats") or {}).get(code)
                        first_familiar = bool(
                            (isinstance(first_ws, dict) and first_ws.get("word") == cands[0]["text"] and int(first_ws.get("commits", 0)) >= 2)
                            or ((pol.get("l4_whitelist") or {}).get(code, {}).get("word") == cands[0]["text"])
                            or ((pol.get("domain_terms") or {}).get(code, {}).get("word") == cands[0]["text"])
                        )
                        if from_live or is_pk or (not first_is_full_2char) or (not first_familiar):
                            cands = [c for c in cands if c["text"] != sw]
                            cands.insert(
                                1,
                                {
                                    "text": sw,
                                    "comment": "纠" if cfg.get("show_ai_badge", True) else "",
                                    "type": "semantic_typo",
                                    "correct_code": scode,
                                    "full_match": True,
                                },
                            )

        return cands

    def _find_semantic_typo(
        self, code: str, pol: dict[str, Any], live: dict[str, Any] | None
    ) -> tuple[str, str, bool, bool] | None:
        if len(code) != 4:
            return None
        tp = (pol.get("typo_map") or {}).get(code)
        if tp and tp.get("word") and not tp.get("auto_commit"):
            return str(tp["word"]), str(tp.get("correct_code") or ""), True, True

        kc = pol.get("key_confusions") or {}
        best: tuple[float, str, str, bool, bool] | None = None

        def consider(tcode: str, word: str, conf: float, base_mult: float, from_live: bool) -> None:
            nonlocal best
            if not word or len(word) != 2:
                return
            ok, dmult, kind = _match_typo_4(code, tcode, kc)
            if not ok:
                return
            sc = conf * dmult * base_mult
            if best is None or sc > best[0]:
                best = (sc, word, tcode, from_live, kind == "personal_key")

        if live:
            for tcode, info in (live.get("l4_by_code") or {}).items():
                if isinstance(info, dict) and float(info.get("confidence", 0)) >= 0.55:
                    consider(tcode, str(info.get("word", "")), float(info.get("confidence", 0.78)), 1.4, True)
        for src_map, mult in ((pol.get("l4_whitelist") or {}, 0.95), (pol.get("domain_terms") or {}, 0.95)):
            for tcode, info in src_map.items():
                if isinstance(info, dict):
                    consider(tcode, str(info.get("word", "")), float(info.get("confidence", 0.90)), mult, False)
        for tcode, info in (pol.get("word_stats") or {}).items():
            if isinstance(info, dict) and int(info.get("commits", 0)) >= 2 and float(info.get("confidence", 0)) >= 0.65:
                consider(tcode, str(info.get("word", "")), float(info.get("confidence", 0.80)), 0.90, False)

        return (best[1], best[2], best[3], best[4]) if best else None

    def _eval_l2_single(self, code: str, pol: dict[str, Any]) -> tuple[bool, str, float, str]:
        """Strict 2-key -> 1-char single character auto-commit ONLY."""
        cfg = pol.get("settings", {})
        if len(code) != 2 or not cfg.get("l2_auto_commit", True) or self.normal_4key_lock:
            return False, "", 0.0, ""
        bl = pol.get("blacklist") or {}
        if code in bl:
            return False, "", 0.0, ""
        prev = self.tracker.snapshot()["last_word"]
        if prev:
            r = (pol.get("l2_rules") or {}).get(f"{prev}|{code}")
            if r and len(r.get("word", "")) == 1:
                return True, "l2_single", float(r.get("confidence", 0.95)), r["word"]
        if cfg.get("local_ai_enabled", True) and cfg.get("local_predict_l2", True):
            lp = (self.local_ai.get_current().get("l2_by_code") or {}).get(code)
            if lp and lp.get("auto_commit") and len(lp.get("word", "")) == 1:
                if float(lp.get("confidence", 0)) >= float(cfg.get("auto_commit_threshold", 0.90)):
                    return True, "l2_live", float(lp["confidence"]), lp["word"]
        return False, "", 0.0, ""

    def _eval_l4(self, code: str, cands: list[dict[str, Any]], pol: dict[str, Any]) -> tuple[bool, str, float]:
        """Strict 4-key -> 2-char word auto-commit ONLY."""
        cfg = pol.get("settings", {})
        th = float(cfg.get("auto_commit_threshold", 0.90))
        if len(code) != 4 or not cfg.get("l4_auto_commit", True) or self.normal_4key_lock:
            return False, "", 0.0
        if code in (pol.get("blacklist") or {}) or not cands:
            return False, "", 0.0
        c0 = cands[0]
        if len(c0["text"]) != 2:
            return False, "", 0.0
        if c0["type"] == "ai_typo":
            tp = (pol.get("typo_map") or {}).get(code, {})
            if cfg.get("auto_commit_typo", False) and tp.get("auto_commit") and tp.get("confidence", 0) >= th:
                return True, "l4_typo", float(tp["confidence"])
            return False, "", 0.0
        if not c0["full_match"]:
            return False, "", 0.0
        wl = (pol.get("l4_whitelist") or {}).get(code)
        if wl and (not wl.get("word") or wl["word"] == c0["text"]):
            return True, "l4_whitelist", float(wl.get("confidence", 0.98))
        if cfg.get("local_ai_enabled", True) and cfg.get("local_predict_l4", True):
            lp = (self.local_ai.get_current().get("l4_by_code") or {}).get(code)
            if lp and lp.get("auto_commit") and lp.get("word") == c0["text"] and lp.get("confidence", 0) >= th:
                return True, "l4_graph_ai", float(lp["confidence"])
        if cfg.get("l4_unique_auto_commit", True) and c0["type"] == "dict":
            dict_full = [c for c in cands if c["full_match"] and c["type"] == "dict"]
            if len(dict_full) == 1:
                return True, "l4_unique", 0.96
        ws = (pol.get("word_stats") or {}).get(code)
        if ws and ws.get("auto_commit") and ws.get("word") == c0["text"] and ws.get("confidence", 0) >= th:
            return True, "l4_habit", float(ws["confidence"])
        return False, "", 0.0

    def _eval_l68(self, code: str, cands: list[dict[str, Any]], pol: dict[str, Any]) -> tuple[bool, str, str, float]:
        cfg = pol.get("settings", {})
        if len(code) not in (6, 8) or not cfg.get("l68_auto_commit", True) or self.normal_4key_lock:
            return False, "", "", 0.0
        if code in (pol.get("blacklist") or {}) or not cands:
            return False, "", "", 0.0
        expected_chars = 3 if len(code) == 6 else 4
        lvl = "L6" if len(code) == 6 else "L8"
        c0 = cands[0]
        if not c0["full_match"] or len(c0["text"]) != expected_chars:
            return False, "", "", 0.0
        rule = (pol.get("l68_rules") or {}).get(code)
        if rule and (not rule.get("word") or rule["word"] == c0["text"]):
            return True, lvl, "l68_rule", float(rule.get("confidence", 0.96))
        if c0["type"] == "dict" and len([c for c in cands if c["full_match"] and c["type"] == "dict"]) == 1:
            return True, lvl, "l68_unique", 0.96
        return False, "", "", 0.0

    def _confirm_positive(self) -> None:
        if self.last_auto_commit and not self.last_auto_commit.get("verified"):
            self.last_auto_commit["verified"] = True
            self.policy.ingest_event(
                {
                    "type": "implicit_positive",
                    "event_id": self.last_auto_commit["event_id"],
                    "level": self.last_auto_commit["level"],
                    "trigger_code": self.last_auto_commit["trigger_code"],
                    "full_code": self.last_auto_commit["full_code"],
                    "committed": self.last_auto_commit["committed"],
                    "context_before": self.last_auto_commit["context_before"],
                }
            )
        self.last_auto_commit = None

    def _trigger_live_predict(self) -> None:
        st = self.tracker.snapshot()
        if st["words"] or st.get("prev_words"):
            self.local_ai.trigger(
                st.get("prompt_context") or st["text"],
                st["words"],
                scene=st["scene"],
                prev_words=st.get("prev_words") or [],
            )

    def process_key(self, key: str) -> dict[str, Any]:
        pol = self.policy.build_policy()
        cfg = pol.get("settings", {})
        page_size = 3
        k = "Space" if key == " " else key

        if k == "Escape":
            self.composing = ""
            self.page = 0
            self.normal_4key_lock = False
            return self.snapshot(pol)

        # Empty composing
        if self.composing == "":
            if self.last_auto_commit:
                elapsed = time.time() - self.last_auto_commit["ts"]
                if elapsed <= float(cfg.get("undo_window_sec", 4.5)):
                    if k == "v":
                        old = self.last_auto_commit["committed"]
                        trig = self.last_auto_commit["trigger_code"]
                        lvl = self.last_auto_commit["level"]
                        if self.committed_text.endswith(old):
                            self.committed_text = self.committed_text[: -len(old)]
                        self.policy.ingest_event(
                            {
                                "type": "explicit_undo_normal4",
                                "event_id": self.last_auto_commit["event_id"],
                                "level": lvl,
                                "trigger_code": trig,
                                "full_code": self.last_auto_commit["full_code"],
                                "wrong_text": old,
                                "context_before": self.last_auto_commit["context_before"],
                            }
                        )
                        self.composing = trig
                        self.page = 0
                        self.normal_4key_lock = True
                        self.last_auto_commit = None
                        self.last_action = f"按 v 撤回「{old}」，还原「{trig}」并锁定正常 4 键"
                        return self.snapshot()

                    if self.last_auto_commit["level"] == "L4" and k in ("u", "i"):
                        rank = 2 if k == "u" else 3
                        cands = self.last_auto_commit["candidates"]
                        if len(cands) >= rank:
                            repl = cands[rank - 1]
                            old = self.last_auto_commit["committed"]
                            if self.committed_text.endswith(old):
                                self.committed_text = self.committed_text[: -len(old)] + repl
                            self.policy.ingest_event(
                                {
                                    "type": "explicit_undo_replace",
                                    "event_id": self.last_auto_commit["event_id"],
                                    "level": "L4",
                                    "trigger_code": self.last_auto_commit["trigger_code"],
                                    "full_code": self.last_auto_commit["full_code"],
                                    "wrong_text": old,
                                    "right_text": repl,
                                    "picked_rank": rank,
                                    "context_before": self.last_auto_commit["context_before"],
                                }
                            )
                            self.last_auto_commit = None
                            self._trigger_live_predict()
                            self.last_action = f"按 {k} 替换：「{old}」→「{repl}」"
                            return self.snapshot()

                if k == "Backspace" and elapsed <= 3.5:
                    old = self.last_auto_commit["committed"]
                    if self.committed_text:
                        self.committed_text = self.committed_text[:-1]
                    self.policy.ingest_event(
                        {
                            "type": "editorial_backspace",
                            "event_id": self.last_auto_commit["event_id"],
                            "level": self.last_auto_commit["level"],
                            "trigger_code": self.last_auto_commit["trigger_code"],
                            "full_code": self.last_auto_commit["full_code"],
                            "wrong_text": old,
                            "context_before": self.last_auto_commit["context_before"],
                        }
                    )
                    self.pending_correction = {
                        "event_id": self.last_auto_commit["event_id"],
                        "code": self.last_auto_commit["full_code"],
                        "word": old,
                        "ts": time.time(),
                    }
                    self.last_auto_commit = None
                    self.last_action = f"改措辞退格（不影响「{old}」直出与顶功）"
                    return self.snapshot()

                if re.fullmatch(r"[a-z]", k) or k in ("Enter", "Space", ",", "."):
                    self._confirm_positive()

            if k == "Backspace":
                self.committed_text = self.committed_text[:-1]
                self.tracker.on_backspace(1)
                return self.snapshot(pol)
            if k == "Enter":
                self.committed_text += "\n"
                self.tracker.append_punct("\n")
                self._trigger_live_predict()
                self.last_action = "已断句并预热下一句预测"
                return self.snapshot(pol)
            if k == "Space":
                self.committed_text += " "
                return self.snapshot(pol)
            if k in (",", "."):
                p = "，" if k == "," else "。"
                self.committed_text += p
                self.tracker.append_punct(p)
                if k == ".":
                    self._trigger_live_predict()
                self.last_action = "逗号续句" if k == "," else "句号断句并预热下一句预测"
                return self.snapshot(pol)
            if re.fullmatch(r"[a-z]", k):
                self.composing = k
                self.page = 0
                return self.snapshot(pol)
            return self.snapshot(pol)

        # Composing non-empty
        if k == "Backspace":
            self.composing = self.composing[:-1]
            if not self.composing:
                self.normal_4key_lock = False
            self.page = 0
            return self.snapshot(pol)

        cands = self._lookup(self.composing, pol)

        if k == "Space":
            if cands:
                idx = min(self.page * page_size, len(cands) - 1)
                ch = cands[idx]
                self._commit_normal(self.composing, ch["text"], idx, False, False, ch["full_match"])
                self.last_action = f"空格上屏：「{ch['text']}」"
            else:
                self.committed_text += self.composing
                self.composing = ""
                self.normal_4key_lock = False
            return self.snapshot()

        if k == "Enter":
            self.committed_text += self.composing
            self.composing = ""
            self.normal_4key_lock = False
            self.tracker.append_punct("\n")
            return self.snapshot(pol)

        if k in (",", "."):
            p = "，" if k == "," else "。"
            if cands:
                idx = min(self.page * page_size, len(cands) - 1)
                self._commit_normal(self.composing, cands[idx]["text"], idx, False, False, True)
            self.committed_text += p
            self.tracker.append_punct(p)
            return self.snapshot()

        if len(self.composing) % 2 == 0 and k in ("u", "i", "v"):
            if k in ("u", "i"):
                offset = 1 if k == "u" else 2
                tidx = self.page * page_size + offset
                if tidx < len(cands):
                    ch = cands[tidx]
                    self._commit_normal(
                        self.composing,
                        ch["text"],
                        tidx,
                        False,
                        True,
                        ch["full_match"],
                        semantic_correct_code=str(ch.get("correct_code", "")) if ch.get("type") == "semantic_typo" else "",
                    )
                    if ch.get("type") == "semantic_typo":
                        self.last_action = f"语义纠错上屏：「{ch['text']}」（已学习错码与键位习惯）"
                    else:
                        self.last_action = f"按 {k} 选第 {tidx+1} 项：「{ch['text']}」"
                return self.snapshot()
            else:
                nxt = (self.page + 1) * page_size
                self.page = (self.page + 1) if nxt < len(cands) else 0
                return self.snapshot(pol)

        # Layer 1 Single-Char Push: 2-key high-purity single char pushes on 3rd key unless prefix3 is protected
        if len(self.composing) == 2 and cfg.get("single_push_enabled", True) and (not self.normal_4key_lock) and re.fullmatch(r"[a-z]", k):
            sp = (pol.get("single_push_map") or {}).get(self.composing)
            if isinstance(sp, dict) and len(str(sp.get("word", ""))) == 1:
                p3 = self.composing + k
                live = self.local_ai.get_current() if cfg.get("local_ai_enabled", True) else None
                live_l4 = (live.get("l4_by_code") or {}) if isinstance(live, dict) else {}
                is_exempt = bool((pol.get("single_push_exemptions") or {}).get(p3)) or any(
                    isinstance(lc, str) and lc.startswith(p3) for lc in live_l4.keys()
                )
                if not is_exempt and cands:
                    sp_w = str(sp["word"])
                    commit_w = sp_w if any(c["text"] == sp_w for c in cands[:3]) else (cands[0]["text"] if len(cands[0]["text"]) == 1 else "")
                    if commit_w:
                        self._commit_normal(self.composing, commit_w, 0, True, False, True)
                        self.composing = k
                        self.page = 0
                        self.last_action = f"单字顶功「{commit_w}」"
                        return self.snapshot()

        if len(self.composing) in (4, 6, 8) and cfg.get("auto_push_5th_key", True) and re.fullmatch(r"[a-z]", k):
            is_l68_prefix = bool((pol.get("l68_prefixes") or {}).get(self.composing))
            # Layer 2 Pseudo-Split Fallback: split unfamiliar 4-key pseudo-word (e.g. zoyi=座椅 + t -> 做 + yit)
            if len(self.composing) == 4 and (not is_l68_prefix) and cfg.get("pseudo_split_enabled", True) and (not self.normal_4key_lock) and cands:
                c0 = cands[0]
                if len(c0["text"]) == 2:
                    live = self.local_ai.get_current() if cfg.get("local_ai_enabled", True) else None
                    live_l4 = (live.get("l4_by_code") or {}) if isinstance(live, dict) else {}
                    live_l2 = (live.get("l2_by_code") or {}) if isinstance(live, dict) else {}
                    protected4 = (
                        ((pol.get("l4_whitelist") or {}).get(self.composing, {}).get("word") == c0["text"])
                        or ((pol.get("domain_terms") or {}).get(self.composing, {}).get("word") == c0["text"])
                        or (live_l4.get(self.composing, {}).get("word") == c0["text"])
                    )
                    if not protected4:
                        split_head = ""
                        ps = (pol.get("pseudo_split_map") or {}).get(self.composing)
                        if isinstance(ps, dict) and len(str(ps.get("head_word", ""))) == 1:
                            split_head = str(ps["head_word"])
                        else:
                            ws4 = (pol.get("word_stats") or {}).get(self.composing)
                            c0_familiar = isinstance(ws4, dict) and ws4.get("word") == c0["text"] and int(ws4.get("commits", 0)) >= 1
                            if not c0_familiar:
                                c2_h = self.composing[:2]
                                p3_t = self.composing[2:] + k
                                from_live_h = False
                                cand_h = ""
                                if isinstance(live_l2.get(c2_h), dict) and len(str(live_l2[c2_h].get("word", ""))) == 1:
                                    cand_h = str(live_l2[c2_h]["word"])
                                    from_live_h = True
                                elif isinstance((pol.get("single_push_map") or {}).get(c2_h), dict):
                                    cand_h = str(pol["single_push_map"][c2_h].get("word", ""))
                                elif isinstance((pol.get("word_stats") or {}).get(c2_h), dict):
                                    ws2 = pol["word_stats"][c2_h]
                                    if len(str(ws2.get("word", ""))) == 1 and int(ws2.get("commits", 0)) >= 3:
                                        cand_h = str(ws2["word"])
                                tail_known = bool((pol.get("tail_prefixes3") or {}).get(p3_t)) or any(
                                    isinstance(lc, str) and lc.startswith(p3_t) for lc in live_l4.keys()
                                )
                                if len(cand_h) == 1 and (tail_known or from_live_h):
                                    split_head = cand_h
                        if split_head:
                            head_code = self.composing[:2]
                            tail3 = self.composing[2:] + k
                            self._commit_normal(head_code, split_head, 0, True, False, True)
                            self.composing = tail3
                            self.page = 0
                            self.last_action = f"伪词拆解顶功「{split_head}」→ 保留 {tail3}"
                            return self.snapshot()

            has_real_word = bool(
                cands
                and cands[0]["full_match"]
                and (cands[0]["type"] == "dict" or (len(self.composing) == 4 and cands[0]["type"] in ("composed", "domain", "l4_live")))
            )
            should_push = (len(self.composing) == 8) or ((not is_l68_prefix) and has_real_word)
            if should_push and cands:
                idx = min(self.page * page_size, len(cands) - 1)
                w = cands[idx]["text"]
                self._commit_normal(self.composing, w, idx, True, False, True)
                self.composing = k
                self.page = 0
                self.last_action = f"顶功上屏「{w}」"
                return self.snapshot()

        if re.fullmatch(r"[a-z]", k):
            self.composing += k
            self.page = 0
            if len(self.composing) == 2:
                ok2, reason, conf, ch_word = self._eval_l2_single(self.composing, pol)
                if ok2 and ch_word:
                    ev_id = self._next_id()
                    prev = self.tracker.snapshot()["last_word"]
                    trig = self.composing
                    self.committed_text += ch_word
                    self.composing = ""
                    self.last_auto_commit = {
                        "event_id": ev_id,
                        "level": "L2",
                        "trigger_code": trig,
                        "full_code": trig,
                        "committed": ch_word,
                        "candidates": [ch_word],
                        "context_before": prev,
                        "reason": reason,
                        "confidence": conf,
                        "ts": time.time(),
                        "verified": False,
                    }
                    self.policy.ingest_event(
                        {
                            "type": "auto_commit",
                            "event_id": ev_id,
                            "level": "L2",
                            "trigger_code": trig,
                            "full_code": trig,
                            "committed": ch_word,
                            "candidates": [ch_word],
                            "reason": reason,
                            "confidence": conf,
                            "context_before": prev,
                        }
                    )
                    self._trigger_live_predict()
                    self.last_action = f"L2 单字直出「{ch_word}」（按 v 可还原 {trig} 走正常 4 键）"
                    return self.snapshot()

            elif len(self.composing) == 4:
                new_cands = self._lookup(self.composing, pol)
                ok4, reason, conf = self._eval_l4(self.composing, new_cands, pol)
                if ok4 and new_cands:
                    word = new_cands[0]["text"]
                    ev_id = self._next_id()
                    prev = self.tracker.snapshot()["last_word"]
                    code = self.composing
                    ctexts = [c["text"] for c in new_cands[:5]]
                    self.committed_text += word
                    self.composing = ""
                    self.last_auto_commit = {
                        "event_id": ev_id,
                        "level": "L4",
                        "trigger_code": code,
                        "full_code": code,
                        "committed": word,
                        "candidates": ctexts,
                        "context_before": prev,
                        "reason": reason,
                        "confidence": conf,
                        "ts": time.time(),
                        "verified": False,
                    }
                    self.policy.ingest_event(
                        {
                            "type": "auto_commit",
                            "event_id": ev_id,
                            "level": "L4",
                            "trigger_code": code,
                            "full_code": code,
                            "committed": word,
                            "candidates": ctexts,
                            "reason": reason,
                            "confidence": conf,
                            "context_before": prev,
                        }
                    )
                    self._trigger_live_predict()
                    self.last_action = f"L4 四键直出「{word}」（{int(conf*100)}%）"
                    return self.snapshot()

            elif len(self.composing) in (6, 8):
                new_cands = self._lookup(self.composing, pol)
                ok68, lvl, reason, conf = self._eval_l68(self.composing, new_cands, pol)
                if ok68 and new_cands:
                    word = new_cands[0]["text"]
                    ev_id = self._next_id()
                    prev = self.tracker.snapshot()["last_word"]
                    code = self.composing
                    ctexts = [c["text"] for c in new_cands[:5]]
                    self.committed_text += word
                    self.composing = ""
                    self.last_auto_commit = {
                        "event_id": ev_id,
                        "level": lvl,
                        "trigger_code": code,
                        "full_code": code,
                        "committed": word,
                        "candidates": ctexts,
                        "context_before": prev,
                        "reason": reason,
                        "confidence": conf,
                        "ts": time.time(),
                        "verified": False,
                    }
                    self.policy.ingest_event(
                        {
                            "type": "auto_commit",
                            "event_id": ev_id,
                            "level": lvl,
                            "trigger_code": code,
                            "full_code": code,
                            "committed": word,
                            "candidates": ctexts,
                            "reason": reason,
                            "confidence": conf,
                            "context_before": prev,
                        }
                    )
                    self._trigger_live_predict()
                    self.last_action = f"{lvl} 整体长词直出「{word}」"
                    return self.snapshot()

            return self.snapshot(pol)

        return self.snapshot(pol)

    def _commit_normal(
        self,
        code: str,
        word: str,
        selected_index: int,
        was_push: bool,
        no_num: bool,
        full_match: bool = True,
        semantic_correct_code: str = "",
    ) -> None:
        self.committed_text += word
        if not full_match and len(code) > 2:
            used_code = code[:2]
            self.composing = code[2:]
        else:
            used_code = code
            self.composing = ""
            self.normal_4key_lock = False
        self.page = 0

        prev_word = self.tracker.snapshot()["last_word"]
        if semantic_correct_code and semantic_correct_code != used_code:
            self.policy.ingest_event(
                {
                    "type": "semantic_typo_pick",
                    "wrong_code": used_code,
                    "correct_code": semantic_correct_code,
                    "committed": word,
                    "selected_index": selected_index,
                    "context_before": prev_word,
                }
            )
            if self.composing == "":
                self._trigger_live_predict()
            return
        if self.pending_correction and (time.time() - self.pending_correction["ts"]) <= 6.0:
            self.policy.ingest_event(
                {
                    "type": "correction_pair",
                    "event_id": self.pending_correction.get("event_id", ""),
                    "wrong_code": self.pending_correction["code"],
                    "wrong_word": self.pending_correction["word"],
                    "right_code": used_code,
                    "right_word": word,
                }
            )
            self.pending_correction = None

        etype = "auto_push" if was_push else ("manual_select" if no_num else "manual_commit")
        self.policy.ingest_event(
            {
                "type": etype,
                "code": used_code,
                "committed": word,
                "selected_index": selected_index,
                "context_before": prev_word,
            }
        )
        if self.composing == "":
            self._trigger_live_predict()

    def snapshot(self, pol: dict[str, Any] | None = None) -> dict[str, Any]:
        p = pol or self.policy.build_policy()
        cands = self._lookup(self.composing, p) if self.composing else []
        page_size = 3
        start = self.page * page_size
        labels = ["␣", "u", "i"] if (len(self.composing) % 2 == 0) else ["␣", "·", "·"]
        visible = [
            {"label": labels[i], "text": c["text"], "comment": c["comment"], "rank": start + i + 1}
            for i, c in enumerate(cands[start : start + page_size])
        ]
        undo_info = None
        if self.last_auto_commit:
            rem = max(0.0, float(p["settings"].get("undo_window_sec", 4.5)) - (time.time() - self.last_auto_commit["ts"]))
            if rem > 0:
                undo_info = {
                    "level": self.last_auto_commit["level"],
                    "trigger_code": self.last_auto_commit["trigger_code"],
                    "committed": self.last_auto_commit["committed"],
                    "candidates": self.last_auto_commit["candidates"],
                }

        live = self.local_ai.get_current()
        matching = [
            it for it in live.get("items", []) if not self.composing or it["code"].startswith(self.composing)
        ]
        return {
            "committed_text": self.committed_text,
            "composing": self.composing,
            "normal_4key_lock": self.normal_4key_lock,
            "page": self.page + 1,
            "total_pages": max(1, (len(cands) + page_size - 1) // page_size) if cands else 0,
            "candidates": visible,
            "undo_banner": undo_info,
            "last_action": self.last_action,
            "sentence": self.tracker.snapshot(),
            "live_predictions": {
                "sentence": live.get("sentence", ""),
                "scene": live.get("scene", "general"),
                "provider": live.get("provider", "idle"),
                "graph_ms": live.get("graph_ms", 0),
                "llm_ms": live.get("llm_ms", 0),
                "items": matching[:8],
            },
        }
