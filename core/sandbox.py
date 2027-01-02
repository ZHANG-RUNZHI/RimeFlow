"""Interactive double-pinyin simulator with an eight-key lookahead window.

The application supplies a separate storage, predictor, tracker and compiler.
The small demonstration dictionary exercises segmentation and selection, not
the coverage or ranking of a native Weasel installation.
"""
from __future__ import annotations

from collections import defaultdict
import re
import time
from typing import Any

from core.conditional import CHAR_GAP, CHAR_LIMIT, MIN_GAP
from core.context_tracker import SentenceTracker
from core.keymap import canonical, is_slip, keyboard_tables
from core.local_ai import LocalAIPredictor
from core.policy import PolicyCompiler
from core.storage import FlowStorage
from core.zrm_codec import load_initial_chars, load_syllable_chars, pinyin_phrase_to_zrm

KEYS = keyboard_tables()
PUNCT = {",": "，", ".": "。", "!": "！", "?": "？", ";": "；", ":": "："}
WINDOW = 8
PAGE = 3


def _match_slip(typed: str, target: str, learned: dict | None) -> tuple[bool, float, str]:
    if not is_slip(typed, target):
        return False, 0.0, ""
    differences = [i for i, (a, b) in enumerate(zip(typed, target)) if a != b]
    if len(differences) == 2:
        return True, 1.25, "transpose"
    i = differences[0]
    a, b = typed[i], target[i]
    role = "final" if i % 2 else "initial"
    if (learned or {}).get(f"{role}:{a}>{b}"):
        return True, 2.0, "personal_key"
    distance = KEYS["neighbors"].get(a, {}).get(b)
    if distance:
        return True, 1 / distance, "qwerty_adj"
    if role == "final" and KEYS["nasal"].get(typed[i-1:i+1], {}).get(target[i-1:i+1]):
        return True, 0.95, "zrm_nasal"
    return False, 0.0, ""


def _match_typo_4(typed: str, target: str, key_confusions: dict | None) -> tuple[bool, float, str]:
    if len(typed) != 4:
        return False, 0.0, ""
    return _match_slip(typed, target, key_confusions)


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
    ("shu ru fa", ["输入法"]),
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
    ("tong hua", ["通话", "童话", "同化"]),
    ("shi jie", ["世界", "时节"]),
    ("tong hua shi jie", ["童话世界", "同化世界"]),
    ("tong hua shi jian", ["通话时间"]),
    ("tong hong", ["通红"]),
    ("zhe li", ["这里"]),
    ("de tian du hou", ["得天独厚"]),
    ("de ti", ["得体"]),
    ("de que", ["的确"]),
    ("zuo yi", ["座椅"]),
    ("gao du", ["高度"]),
    ("yi tao", ["一套"]),
    ("le yi", ["乐意"]),
    ("yi chuan", ["遗传", "一串", "一船"]),
    ("yi chang", ["异常", "一场"]),
    ("yi chan", ["遗产"]),
    ("yi tiao", ["一条"]),
    ("fa song", ["发送"]),
    ("duan xin", ["短信"]),
    ("ding xin", ["定心"]),
    ("deng xin", ["灯芯"]),
    ("xue xin", ["学信"]),
    ("tong bu", ["同步"]),
    ("tou su", ["投诉"]),
    ("xue xiao", ["学校"]),
    ("xie tiao", ["协调"]),
    ("chu fa", ["出发"]),
    ("du shu", ["读书"]),
    ("hui yi", ["会议", "回忆"]),
    ("nv er", ["女儿"]),
    ("xin qing", ["心情"]),
    ("xing qing", ["性情"]),
    ("chun tian", ["春天"]),
    ("chong tian", ["冲天"]),
    ("an quan", ["安全"]),
    ("qu nian", ["去年"]),
    ("yi qi", ["一起"]),
    ("he xin", ["核心"]),
    ("wo lei", ["我累"]),
    ("dong tian", ["冬天"]),
    ("ni men", ["你们"]),
    ("cheng du", ["成都"]),
    ("shang bang", ["上榜"]),
    ("quan li", ["权利", "权力"]),
    ("gong si", ["公司","公示","公式"]),
    ("shi yan", ["实验","试验","饰演","食盐","誓言","四眼"]),
    ("zuo cai", ["做菜"]), ("shao xu", ["少许"]),
    ("shu xue", ["数学"]), ("tui dao", ["推导"]), ("yong hu", ["用户"]),
    ("jia zu", ["家族"]), ("tong nian", ["童年"]), ("mei hao", ["美好"]),
    ("fan ying", ["反应","反映"]), ("shi pin", ["视频","食品"]),
    ("guo min", ["过敏"]), ("zhao kai", ["召开"]), ("gong zuo", ["工作"]),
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
# Relative counts in the bundled fallback lexicon, where it has homophones.
SAMPLE_WEIGHTS = {
    "通话": 154220, "童话": 138260, "同化": 22530,
    "时间": 504677, "事件": 500566, "实践": 500546,
    "权利": 200000, "权力": 200000, "座椅": 175015, "桌椅": 41615,
    "遗传": 143645, "一串": 58660,
}


class FlowSandbox:
    def __init__(
        self, storage: FlowStorage, policy: PolicyCompiler, local_ai: LocalAIPredictor,
        tracker: SentenceTracker, *, isolated: bool = True,
    ) -> None:
        self.storage = storage
        self.policy = policy
        self.local_ai = local_ai
        self.tracker = tracker
        self.isolated = isolated
        self.ranker = None
        self.request = ""
        self.reset()

    def reset(self) -> dict[str, Any]:
        self.committed_text = ""
        self.pending_keys = ""
        self.last_action = "就绪"
        self._edit("")
        self.tracker.reset_all()
        if self.ranker:
            self.ranker.context(self.tracker.snapshot()["scope"],"",reset=True)
        self.request = ""
        self.local_ai.clear_predictions(scope=self.tracker.snapshot()["scope"])
        return self.snapshot()

    def _edit(self, raw: str) -> None:
        self.composing = raw[:WINDOW]
        self.pending_keys = raw[WINDOW:]
        self.page = 0
        # A result arriving after rendering may not move a visible candidate.
        self._visible = None
        self.presentation = {}
        if self.ranker and len(raw) in (1,3,5,7):
            st = self.tracker.snapshot()
            if len(raw) == 1 and not st["words"]:
                self.request = ""
                return
            prefix = canonical(raw)
            words = [] if len(raw) == 1 else [
                w for c,ws in PHRASE_DICT.items() if len(c)==len(raw)+1 and c.startswith(prefix) for w in ws]
            self.request = self.ranker.preview(st["scope"], prefix, words)

    def _trigger_live_predict(self) -> None:
        st = self.tracker.snapshot()
        if self.ranker:
            settings = self.storage.get_settings()
            self.ranker.context(st["scope"], st["prompt_context"],
                                allow_chars=settings["local_predict_l2"], allow_words=settings["local_predict_l4"])
            self.request=""
        if st["words"] or st.get("prev_words"):
            self.local_ai.trigger(st.get("prompt_context") or st["text"], st["words"],
                                  scene=st.get("scene", "general"), prev_words=st.get("prev_words") or [],
                                  scope=st["scope"])
        else:
            self.local_ai.clear_predictions(scope=st["scope"])

    def mouse_send(self) -> dict[str, Any]:
        if self.composing:
            self.last_action = "请先确认当前编码"
            return self.snapshot()
        self.policy.confirm_choices()
        staged = self.tracker.flush_to_staging("mouse_click")
        if staged:
            self.committed_text += "\n"
            self.last_action = "模拟发送完成"
            self._trigger_live_predict()
        else:
            self.last_action = "没有已确认的内容"
        return self.snapshot()

    def _words(self, code: str, pol: dict) -> list[str]:
        if not code:
            return []
        if len(code) == 1:
            if code in "uiv":
                return []
            words = list(load_initial_chars().get(code, []))
        elif len(code) == 2:
            words = list(load_syllable_chars().get(code, []))
        else:
            words = list(PHRASE_DICT.get(code, []))
        if not pol.get("settings", {}).get("enabled", True):
            return words
        for name in ("domain_terms", "l4_whitelist", "l68_rules"):
            word = (pol.get(name, {}).get(code) or {}).get("word", "")
            if word and len(code) == 2*len(word) and word not in words:
                words.append(word)
        return words

    def _compose(self, code: str, pol: dict) -> tuple[str, int] | None:
        # Compare exact words and sequences over the same number of original keys.
        # When two paths tie, prefer the longer last word, e.g. 做 + 一个.
        paths = {0: (0, 0, "", 0)}
        for end in range(2, len(code)+1, 2):
            for start in range(0, end, 2):
                if start not in paths:
                    continue
                words = self._words(code[start:end], pol)
                if not words:
                    continue
                score, _, text, first = paths[start]
                width = end-start
                choice = (score+width*width, width, text+words[0], first or width)
                if end not in paths or choice[:2] > paths[end][:2]:
                    paths[end] = choice
        return paths[len(code)][2:] if len(code) in paths else None

    def _corrections(self, code: str, pol: dict, live: dict) -> list[tuple[str, str]]:
        if len(code) not in (4, 6, 8):
            return []
        scores = {}
        def consider(target, text, weight):
            if len(target) != len(code) or len(text)*2 != len(code) or target in pol.get("blacklist", {}):
                return
            ok, factor, _ = _match_slip(code, target, pol.get("key_confusions"))
            if ok:
                pair = (text, target)
                scores[pair] = max(scores.get(pair, 0), weight * factor)

        picked = pol.get("typo_map", {}).get(code)
        if picked:
            for entry in picked.get("candidates", [picked]):
                target = entry.get("correct_code", "")
                word = entry.get("word", "")
                if (is_slip(code, target) and len(word)*2 == len(code)
                        and target not in pol.get("blacklist", {})):
                    scores[word, target] = 10.0 + entry.get("occurrences", 0)
        original = bool(PHRASE_DICT.get(code))
        if not original:
            for target, words in PHRASE_DICT.items():
                consider(target, words[0], 0.5)
        tables = ("word_stats",) if original else ("l4_whitelist", "l68_rules", "domain_terms", "word_stats")
        for name in tables:
            for target, item in pol.get(name, {}).items():
                if name == "word_stats" and item.get("commits", 0) < 2:
                    continue
                if original and not (len(code)==len(target) and target[:-2]==code[:-2]
                        and KEYS["nasal"].get(code[-2:], {}).get(target[-2:])):
                    continue
                consider(target, item.get("word", ""), float(item.get("confidence", 0.8)))
        for target, item in live.get("l4_by_code", {}).items():
            if item.get("promote", True) and item.get("confidence", 0) >= 0.55:
                consider(target, item.get("word", ""), item["confidence"]*1.4)
        return sorted(scores, key=lambda pair: -scores[pair])

    def _lookup(self, raw: str, pol: dict) -> list[dict[str, Any]]:
        if not raw:
            return []
        code = canonical(raw)
        settings = pol.get("settings", {})
        enabled = settings.get("enabled", True) and code not in pol.get("blacklist", {})
        # Disabling the external model still leaves the local graph available.
        live = self.local_ai.get_current() if enabled else {}
        words = self._words(code, pol)
        limit = CHAR_LIMIT if len(code) == 2 else 6
        self.presentation = dict(raw=raw, native=words[:limit], reason="native")
        candidates = []
        seen = set()

        def add(text, width, kind="dict", label="", target=""):
            if text and (text, width) not in seen:
                candidates.append({"text": text, "consumed": width, "type": kind,
                                   "full_match": width == len(code), "comment": label, "correct_code": target})
                seen.add((text, width))

        if enabled:
            english = pol.get("english_habits", {}).get(raw, {})
            add(english.get("word"), len(raw), "english")
            previous = self.tracker.snapshot().get("last_word", "")
            prediction = live.get("l2_by_code" if len(code) == 2 else "l4_by_code", {}).get(code, {})
            predicted = prediction.get("word") if prediction.get("promote", True) else None
            context = (pol.get("l2_rules", {}).get(f"{previous}|{code}")
                       or pol.get("l68_rules", {}).get(code, {}))
            fixed = context.get("word") if context.get("source") in ("user", "user_locked") else None
            history = pol.get("word_stats", {}).get(code, {})
            preferred = history.get("commits", 0) >= 2 and history.get("confidence", 0) >= 0.80
            target = (pol.get("pin_words", {}).get(code) or fixed or predicted or
                      context.get("word") or pol.get("domain_terms", {}).get(code, {}).get("word") or
                      pol.get("l4_whitelist", {}).get(code, {}).get("word"))
            from_history = not target and preferred
            if from_history:
                target = history.get("word")
            if target:
                self.presentation["reason"] = "priority"
            single = len(code) == 2
            scoring = settings.get("local_predict_l2" if single else "local_predict_l4", True)
            if (self.ranker and self.request and scoring and len(words)>1 and len(code) in (2,4,6,8)
                    and (not target or (from_history and len(code)<=4))):
                scores = self.ranker.preview_result(self.tracker.snapshot()["scope"], self.request, code)
                if all(w in scores for w in words[:3]) and (not target or target in scores):
                    best = sorted((w for w in words[:limit] if w in scores), key=scores.get, reverse=True)
                    gap = scores[best[0]] - scores[best[1]]
                    if target and best[0] != target:
                        gap = min(gap, scores[best[0]] - scores[target])
                    self.presentation.update(scores=scores, gap=gap, reason="priority" if target else "close",
                                             model=self.ranker.model)
                    threshold = (CHAR_GAP if single else MIN_GAP) * (2 if target or best[0] not in words[:3] else 1)
                    if gap >= threshold and best[0] != target:
                        self.presentation["reason"] = "context_over_history" if target else "whole_word"
                        target = best[0]
                        self.last_action = "本地单字预测" if single else "本地整词预测"
            if target in words:
                words.remove(target)
                words.insert(0, target)
        if len(code) == 1 or len(code) % 2 == 0:
            for word in words:
                add(word, len(code))
        if not words and len(code) >= 4 and len(code) % 2 == 0:
            composed = self._compose(code, pol)
            if composed:
                add(composed[0], len(code), "composed", "组词")
        if enabled and settings.get("semantic_typo_enabled", True):
            suggestions = self._corrections(code, pol, live)
            limit = 1 if candidates else 3
            for text, correct in suggestions[:limit]:
                before = len(candidates)
                add(text, len(code), "semantic_typo", "纠", correct)
                if len(candidates) > before and limit == 1:
                    candidates.insert(1, candidates.pop())
        # Partial items explicitly describe the prefix they consume.
        for width in range((len(code)-1)//2*2, 1, -2):
            for word in self._words(code[:width], pol)[:3]:
                add(word, width, "partial", "前段")
        if candidates:
            self.presentation["first"]=candidates[0]["text"]
        return candidates

    def _menu(self, pol: dict) -> list[dict]:
        if self._visible is None:
            self._visible = self._lookup(self.composing, pol)
        return self._visible

    @staticmethod
    def _extends(code: str, pol: dict) -> bool:
        # A single transpose can cross a 4/5 boundary. Preserve it while the
        # rest of a longer word is still being typed.
        for table in (PHRASE_DICT, pol.get("l68_rules", {}), pol.get("domain_terms", {})):
            for target in table:
                if len(target) < len(code):
                    continue
                part = target[:len(code)]
                if part == code:
                    return True
                diff = [i for i, (a,b) in enumerate(zip(code, part)) if a != b]
                if len(diff) == 2 and diff[1] == diff[0]+1 and code[diff[0]:diff[1]+1] == part[diff[0]:diff[1]+1][::-1]:
                    return True
        return False

    def _push(self, key: str, pol: dict, menu: list[dict]) -> tuple[int, str] | None:
        cfg = pol.get("settings", {})
        raw = self.composing
        if not cfg.get("enabled", True) or not cfg.get("auto_push_5th_key", True):
            return None
        if (len(raw) < 2 or len(raw) % 2 or
                any(word.startswith(raw+key) for word in pol.get("english_habits", {}))):
            return None
        code = canonical(raw)
        extended = canonical(raw+key)
        if code in pol.get("blacklist", {}) or (len(raw) < WINDOW and self._extends(extended, pol)):
            return None
        idx = self.page * PAGE
        head = menu[idx] if idx < len(menu) else None
        if not head or not head["full_match"] or head["type"] in ("semantic_typo", "english"):
            return None
        if len(raw) == 2:
            sp = pol.get("single_push_map", {}).get(code)
            if (not cfg.get("single_push_enabled", True) or not sp or sp["word"] != head["text"]
                    or pol.get("single_push_exemptions", {}).get(extended)):
                return None
        elif len(raw) == 4:
            if head["type"] == "composed" or self._extends(extended[2:], pol):
                return None
            if cfg.get("pseudo_split_enabled", True) and code in pol.get("pseudo_split_map", {}):
                return None
            # Keep near-ties open until the next syllable resolves the boundary.
            weights = sorted((SAMPLE_WEIGHTS.get(w, 0) for w in PHRASE_DICT.get(code, ())), reverse=True)
            if (len(weights) > 1 and weights[0] and weights[1] >= 0.75 * weights[0]
                    and code not in pol.get("pin_words", {})):
                return None
        elif len(raw) == 6 and head["type"] == "composed":
            # The sixth letter completes a syllable. Wait for the seventh
            # before releasing a prefix of the still-visible first choice.
            result = self._compose(code, pol)
            if self.page or not result or result[0] != head["text"]:
                return None
            if result[1] == 2 and cfg.get("single_push_enabled", True) and self._words(code[2:], pol):
                return 2, result[0][0]
            if result[1] == 4 and self._words(code[:4], pol):
                return 4, result[0][:2]
            return None
        return len(raw), head["text"]

    def _commit(self, text: str, width: int, menu: list[dict], key: str, push=False, idx=None) -> None:
        raw = self.composing[:width]
        if idx is None:
            idx = next((i for i,c in enumerate(menu) if c["text"] == text and c["consumed"] == width), -1)
        selected = menu[idx] if idx >= 0 else {}
        prev = self.tracker.snapshot()
        kind = "auto_push" if push else "manual_select" if key in ("u","i") else "manual_commit"
        event = dict(type=kind, code=raw, raw_code=raw, input_before=self.composing, committed=text,
                     selected_index=idx, selected_key=key, candidates=[c["text"] for c in menu[:(self.page+1)*PAGE]],
                     choice_id=str(time.monotonic_ns()), page_size=PAGE, presentation=self.presentation,
                     context_before=prev["last_word"], context_window="".join(prev["words"][-6:]))
        if selected.get("correct_code") and not push:
            event.update(type="semantic_typo_pick", wrong_code=raw, correct_code=selected["correct_code"])
        self.policy.ingest_event(event)
        self.committed_text += text
        self._trigger_live_predict()
        self._edit(self.composing[width:]+self.pending_keys)
        self.last_action = ("顶功" if push else "选词") + f"「{text}」"

    def _backspace(self) -> None:
        if self.pending_keys:
            self.pending_keys = self.pending_keys[:-1]
        elif self.composing:
            self._edit(self.composing[:-1])
        elif self.committed_text:
            self.committed_text = self.committed_text[:-1]
            self.policy.ingest_event({"type":"raw_backspace", "count":1})
            self._trigger_live_predict()
        self.last_action = "退格"

    def process_key(self, key: str) -> dict[str, Any]:
        k = "Space" if key == " " else key
        if k == "Escape":
            self._edit("")
            self.last_action = "已取消当前编码"
        elif k in ("Backspace", "BackSpace"):
            self._backspace()
        elif k == "Enter":
            if self.composing:
                self.committed_text += self.composing + self.pending_keys
                self._edit("")
                self.last_action = "确认原码"
            else:
                self.policy.ingest_event({"type":"sentence_boundary", "char":"\n"})
                self.committed_text += "\n"
                self.last_action = "模拟回车"
                self._trigger_live_predict()
        else:
            pol = self.policy.build_policy()
            menu = self._menu(pol)
            even = self._selection_letters(menu)
            if k in ("Tab","-","=") or (k=="v" and (self.page>0 or even)):
                if not menu:
                    return self.snapshot(pol)
                step = -1 if k in ("v","-") else 1
                self.page = max(0,min(self.page+step,(len(menu)-1)//PAGE))
                self.last_action = "上一页" if step<0 else "下一页"
            elif k in ("Space","1","2","3") or (even and k in ("u","i")):
                offset = {"Space":0, "1":0, "2":1, "3":2, "u":1, "i":2}[k]
                idx = self.page*PAGE+offset
                if idx < len(menu):
                    item = menu[idx]
                    self._commit(item["text"],item["consumed"],menu,k,idx=idx)
                elif k=="Space" and not self.composing:
                    self.committed_text += " "
            elif k in PUNCT:
                idx = self.page*PAGE
                if self.composing and idx < len(menu):
                    item = menu[idx]
                    if item["full_match"] and item["type"] != "semantic_typo" and not self.pending_keys:
                        self._commit(item["text"],item["consumed"],menu,k,idx=idx)
                if self.composing:
                    self.last_action = "请先确认当前编码"
                else:
                    self.committed_text += PUNCT[k]
                    self.policy.ingest_event({"type":"sentence_boundary","char":PUNCT[k]})
                    self._trigger_live_predict()
                    self.last_action = "标点"
            elif re.fullmatch("[a-z]", k):
                decision = None if self.pending_keys else self._push(k,pol,menu)
                if decision:
                    width, text = decision
                    self._commit(text, width, menu, k, push=True)
                if len(self.composing) >= WINDOW:
                    self.pending_keys += k
                    self.last_action = "请选择候选，后续按键已暂存"
                else:
                    self._edit(self.composing+k)
                    if not decision:
                        self.last_action = "输入中"
        return self.snapshot()

    def _selection_letters(self, menu: list[dict]) -> bool:
        return (bool(menu) and menu[0]["type"] != "english"
                and (len(self.composing) + len(self.pending_keys)) % 2 == 0)

    def snapshot(self, pol: dict[str, Any] | None = None) -> dict[str, Any]:
        menu = self._menu(pol or self.policy.build_policy())
        start = self.page*PAGE
        selection_letters = self._selection_letters(menu)
        labels = ("␣","u","i") if selection_letters else ("␣","2","3")
        visible = [dict(c,label=labels[i],rank=start+i+1) for i,c in enumerate(menu[start:start+PAGE])]
        live = self.local_ai.get_current()
        matches = [item for item in live.get("items", []) if item.get("code","").startswith(canonical(self.composing))]
        return dict(isolated=self.isolated, committed_text=self.committed_text, composing=self.composing,
                    pending_keys=self.pending_keys, page=self.page+1, total_pages=(len(menu)+PAGE-1)//PAGE,
                    next_page_key="Tab", previous_page_key="v" if self.page or selection_letters else "-",
                    candidates=visible, last_action=self.last_action, sentence=self.tracker.snapshot(),
                    normal_4key_lock=False, undo_banner=None,
                    live_predictions=dict(sentence=live.get("sentence",""), scene=live.get("scene","general"),
                                          provider=live.get("provider","idle"), graph_ms=live.get("graph_ms",0),
                                          llm_ms=live.get("llm_ms",0), items=matches[:8]))
