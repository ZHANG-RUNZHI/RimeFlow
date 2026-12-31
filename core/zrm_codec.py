"""
Natural Code (自然码双拼) + z=zh, c=ch, s=sh fuzzy codec.
Uses the official 8,183-char and 365-syllable frequency tables extracted from iDvel/rime-ice.
"""

from __future__ import annotations

import itertools
import json
from functools import lru_cache
from pathlib import Path

_DATA_DIR = Path(__file__).resolve().parent / "data"


@lru_cache(maxsize=1)
def load_char_pinyin() -> dict[str, list[str]]:
    p = _DATA_DIR / "char_pinyin.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


@lru_cache(maxsize=1)
def load_syllable_chars() -> dict[str, list[str]]:
    p = _DATA_DIR / "zrm_syllable_chars.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


@lru_cache(maxsize=1)
def load_initial_chars() -> dict[str, list[str]]:
    """Frequency-ranked 1-letter abbrev index derived directly from rime-ice 8105.dict.yaml."""
    p = _DATA_DIR / "zrm_initial_chars.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


FINAL_MAP: dict[str, str] = {
    "a": "a", "o": "o", "e": "e", "i": "i", "u": "u", "v": "v",
    "iu": "q", "ia": "w", "ua": "w", "uan": "r", "van": "r",
    "ue": "t", "ve": "t", "ing": "y", "uai": "y", "uo": "o",
    "un": "p", "vn": "p", "ong": "s", "iong": "s",
    "iang": "d", "uang": "d", "en": "f", "eng": "g",
    "ang": "h", "an": "j", "ao": "k", "ai": "l",
    "ei": "z", "ie": "x", "iao": "c", "ui": "v",
    "ou": "b", "in": "n", "ian": "m",
}


def syllable_to_zrm(py: str) -> str:
    s = py.strip().lower().replace("ü", "v")
    if not s:
        return ""
    if s.startswith("zh"):
        s = "z" + s[2:]
    elif s.startswith("ch"):
        s = "c" + s[2:]
    elif s.startswith("sh"):
        s = "s" + s[2:]

    if s[0] in "aoe":
        if s in ("a", "o", "e"):
            return s + s
        if s in ("ai", "an", "ao", "ei", "en", "er", "ou"):
            return s
        if s == "ang":
            return "ah"
        if s == "eng":
            return "eg"
        return s[:2]

    initial = s[0]
    final = s[1:]
    if initial in "jqxy" and final == "v":
        final = "u"
    return initial + FINAL_MAP.get(final, final[:1])


def pinyin_phrase_to_zrm(pinyin_seq: str) -> str:
    return "".join(syllable_to_zrm(tok) for tok in pinyin_seq.split())


def word_to_zrm_codes(word: str, max_variants: int = 4) -> list[str]:
    word = word.strip()
    if not word:
        return []
    table = load_char_pinyin()
    per_char: list[list[str]] = []
    for ch in word:
        readings = table.get(ch)
        if not readings:
            return []
        zrms: list[str] = []
        for py in readings:
            z = syllable_to_zrm(py)
            if len(z) == 2 and z not in zrms:
                zrms.append(z)
        if not zrms:
            return []
        per_char.append(zrms)

    codes: list[str] = []
    for combo in itertools.product(*per_char):
        code = "".join(combo)
        if code not in codes:
            codes.append(code)
            if len(codes) >= max_variants:
                break
    return codes
