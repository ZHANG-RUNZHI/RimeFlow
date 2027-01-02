"""Local input counts. No text, spelling, window or timestamp is persisted here."""
from collections import Counter
import re
import time

from core.context_tracker import SENTENCE_END_CHARS
from core.keymap import is_slip


class Rhythm:
    commits = {"auto_push", "manual_select", "manual_commit", "semantic_typo_pick"}
    signals = {"offer", "blocked", "erase_code", "retype"}
    deletes = {"raw_backspace", "implicit_backspace", "editorial_backspace"}

    def __init__(self):
        self.reset()

    def reset(self):
        self.scope = None
        self.last = 0
        self.in_run = False
        self.day = ""
        self.rewrite = None

    def observe(self, event, before, after):
        """Called by the single event reader inside the active draft lock."""
        if (event.get("sensitive") or not before["learnable"] or before.get("sensitive")
                or event.get("scope") != before["scope"] or not after["learnable"]
                or before["scope"] != after["scope"]):
            self.reset()
            return {}
        now = time.monotonic()
        day = time.strftime("%Y%m%d")
        if self.scope != before["scope"] or now-self.last > 30 or day!=self.day:
            self.reset()
        self.day, self.scope, self.last = day, before["scope"], now
        counts = Counter()
        kind = event.get("type")
        if kind == "flow_signal":
            key = event.get("action")
            if key in self.signals:
                counts[key] += 1
                if key == "offer" and event.get("swap"):
                    counts["swap_offer"] += 1
                if key == "erase_code":
                    self.in_run = False
        elif kind in self.deletes:
            amount = len(before["text"]) - len(after["text"])
            if amount > 0:
                counts["erase_text"] += amount
            self.in_run = False
            if self.rewrite:
                ref = self.rewrite
                if len(after["text"]) < ref["start"] or now-ref["time"]>6:
                    self.rewrite = None
                elif not ref["edited"] and len(after["text"]) < ref["end"]:
                    ref["edited"] = True
                    counts[ref["kind"]+"_undo"] += 1
        elif kind in self.commits:
            word = event.get("committed", "")
            if (not word or not event.get("code") or len(after["text"]) != len(before["text"])+len(word)
                    or not after["text"].endswith(word)):
                return {}
            size = len(re.findall(r"[\u3400-\u9fff\uf900-\ufaff\U00020000-\U000323af]", word))
            if not size:
                self.reset()
                return {}
            counts["chars"] += size
            pushed = kind=="auto_push"
            corrected = kind=="semantic_typo_pick"
            rank = event.get("selected_index", -1)
            selected = not pushed and (corrected or (type(rank) is int and rank>0))
            if selected:
                counts["select"] += 1
            if selected or (not pushed and rank!=0):
                self.in_run = False
            else:
                counts["run_chars"] += size
                if not self.in_run:
                    counts["runs"] += 1
                self.in_run = True
            old = self.rewrite
            if (old and old["kind"]=="push" and old["edited"] and now-old["time"]<=6
                    and len(before["text"])==old["start"] and word!=old["word"]):
                counts["push_retype"] += 1
            self.rewrite = None
            if pushed or corrected:
                name = "push" if pushed else "pick"
                counts[name] += 1
                self.rewrite = dict(start=len(before["text"]), end=len(after["text"]),
                                    time=now, kind=name, edited=False, word=word)
            if corrected:
                a,b = event.get("wrong_code",""),event.get("correct_code","")
                if is_slip(a,b) and sum(x!=y for x,y in zip(a,b))==2:
                    counts["swap_pick"] += 1
            display = event.get("presentation") or {}
            if (isinstance(display,dict) and display.get("reason") in ("overlap","continuation")
                    and display.get("continuation")==word):
                counts["lookahead"] += 1
        elif kind=="position_unknown" or (kind=="sentence_boundary" and event.get("char") in SENTENCE_END_CHARS):
            self.reset()
        return counts

    @staticmethod
    def summary(metrics):
        def period(prefix):
            raw = {k[len(prefix):]:v for k,v in metrics.items() if k.startswith(prefix)}
            chars = raw.get("chars", 0)
            runs = raw.get("runs", 0)
            raw["erases"] = raw.get("erase_text", 0)+raw.get("erase_code", 0)
            raw["erase_rate"] = round(100*raw["erases"]/chars, 2) if chars else None
            raw["select_rate"] = round(100*raw.get("select",0)/chars, 2) if chars else None
            raw["average"] = round(raw.get("run_chars",0)/runs, 1) if runs else None
            return raw
        return {"today":period("daily_") if metrics.get("rhythm_date")==int(time.strftime("%Y%m%d")) else {},
                "total":period("flow_")}
