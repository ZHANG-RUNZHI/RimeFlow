"""Provisional decisions belong to the window draft until it has a boundary."""
from __future__ import annotations

import time
from typing import Any
from core.keymap import canonical, is_slip

MANUAL = {"manual_commit","manual_select","semantic_typo_pick"}


def observe(choices: list[dict], snap: dict, event: dict[str, Any]) -> None:
    now = time.time()
    word = event["committed"]
    key = event.get("selected_key","")
    kind = event["type"]
    rank = event["selected_index"]
    size = event.get("page_size",3)
    if type(size) is not int or not 1<=size<=10:
        size=3
    start = len(snap["text"])
    menu = event.get("candidates")
    if not isinstance(menu,list) or not all(isinstance(t,str) for t in menu):
        menu = []
    if not 0<=rank<len(menu) or menu[rank]!=word:
        rank = -1
    page = rank//size if rank>=0 else -1
    visible = menu[page*size:(page+1)*size] if page>=0 else []
    pres = event.get("presentation") or {}
    if not isinstance(pres,dict) or pres.get("raw") != event.get("input_before"):
        pres={}
    raw = event["raw_code"]
    correct = event.get("correct_code","") if kind=="semantic_typo_pick" else raw
    valid = kind!="semantic_typo_pick" or (is_slip(raw,correct) and len(word)*2==len(correct))
    if len(correct)==2*len(word) and not word.isascii():
        correct=canonical(correct)
    row = dict(id=snap["scope"]+"-"+str(event["choice_id"]),time=now,
               start=start,end=start+len(word),before=snap["prompt_context"],clause=snap["text"][-6:],
               previous=snap["last_word"],scene=snap["scene"],code=correct,raw=raw,
               input=event.get("input_before",raw),word=word,kind=kind,rank=rank,page=page,
               visible=visible,key=key,valid=valid,display=pres,outcome="pending")
    if choices and kind in MANUAL:
        old = choices[-1]
        a, b = old["raw"], raw
        related = (canonical(a)==canonical(b) or is_slip(a,b) or
                   ({len(a),len(b)}=={2,4} and a[:2]==b[:2]))
        if (related and old["outcome"]=="edited" and old["start"]==start and old["word"]!=word
                and 0<=now-old["edit_time"]<=6):
            # Only link a rewrite at the same deleted span, never a later edit.
            old["outcome"]="replaced"
            old["replacement_id"]=row["id"]
            old["replacement"]=word
            if kind!="semantic_typo_pick" and old["kind"]!="semantic_typo_pick":
                row["retyped"]={"wrong_code":old["raw"],"right_code":raw,
                                "wrong_word":old["word"],"right_word":word}
    choices.append(row)


def exact_options(display: dict) -> list[str]:
    options = []
    for name in ("native", "pairs"):
        rows = display.get(name)
        if isinstance(rows, list) and all(isinstance(w, str) for w in rows):
            options.extend(rows)
    return list(dict.fromkeys(options))


def pair_preferences(samples: list[dict], stats: dict) -> dict[str, str]:
    """A manual contrast between two exact 4+4 readings is weak suffix evidence.
    Do not turn it into an extra commit, a pin, or a training signal for a push.
    """
    counts = {}
    for row in samples:
        code, word = row["code"], row["word"]
        if (not row["eligible"] or row["rank"] <= 0 or len(code) != 8 or len(word) != 4
                or code not in stats or row["kind"] not in ("manual_select", "manual_commit")):
            continue
        pairs = row["display"].get("pairs") or []
        if word not in pairs or not any(w != word and w in pairs and w[:2] == word[:2] for w in row["visible"]):
            continue
        bucket = counts.setdefault(code[4:], {})
        bucket[word[2:]] = bucket.get(word[2:], 0) + 1
    result = {}
    for suffix, bucket in counts.items():
        winner = max(bucket, key=bucket.get)
        if bucket[winner] >= 2 and bucket[winner] >= .8 * sum(bucket.values()):
            result[suffix] = winner
    return result


def finalize(storage, choices: list[dict], text: str, apply_pair) -> bool:
    changed=False
    for row in choices:
        if row["outcome"]=="pending":
            row["outcome"]="kept" if text[row["start"]:row["end"]]==row["word"] else "edited"
        explicit = (row["outcome"]=="kept" and row["kind"] in MANUAL and row["rank"]>=0 and row["valid"])
        # A partial or corrected span is useful for repair analysis, but cannot
        # serve as a same-code homophone preference example.
        full = row["input"]==row["raw"] and len(row["raw"]) in (4,6,8)
        native = exact_options(row["display"])
        row["eligible"]=bool(explicit and full and row["kind"]!="semantic_typo_pick" and
                             len(row["word"])*2==len(row["raw"]) and row["word"] in native and
                             any(w!=row["word"] and w in native for w in row["visible"]))
        row["confirmed_at"]=time.time()
        if not storage.save_choice(row):
            continue
        if row["kind"]=="auto_push" and row["outcome"]=="kept":
            storage.inc_metric("spaces_saved_push")
        if not explicit:
            continue
        if row["kind"]=="semantic_typo_pick":
            alternate = row["code"]
            storage.upsert_typo(row["raw"],alternate,row["word"],source="semantic_typo")
            storage.learn_key_confusions_from_pair(row["raw"],alternate)
        elif row.get("retyped"):
            apply_pair(row["retyped"])
        storage.record_normal_commit(row["code"],row["word"],selected_index=row["rank"],
                                     no_num=row["key"] in ("u","i"),context_before=row["previous"],
                                     clause=row["clause"])
        changed=True
    return changed


def comparisons(samples: list[dict]):
    """Only compare explicitly confirmed, visible, exact alternatives."""
    for row in samples:
        if not row["eligible"]:
            continue
        options = exact_options(row["display"])
        shown = list(dict.fromkeys(w for w in row["visible"] if w in options))
        yield dict(time=row["time"], confirmed_at=row["confirmed_at"],context=row["before"],
                   code=row["code"],candidates=shown,selected=row["word"],page=row["page"],
                   original=options,reason=row["display"].get("reason","native"),
                   scores=row["display"].get("scores",{}),model=row["display"].get("model"))
