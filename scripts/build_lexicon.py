"""Compile a local rime-ice base.dict.yaml into plain-text shards for RimeFlow.

The tab-separated data section supplies pronunciation and integer frequency.
Use the dictionary reading for polyphonic words. Never write derived data to
the source tree unless that is the explicitly requested output directory.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from functools import lru_cache
import io
import os
from pathlib import Path
import re
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.zrm_codec import load_syllable_chars, syllable_to_zrm

_WORD = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]{2,4}")
_SYLLABLE = re.compile(r"[a-zü]{1,6}")


@lru_cache(maxsize=1024)
def _encode(syllable: str) -> str:
    if not _SYLLABLE.fullmatch(syllable):
        return ""
    zrm = syllable_to_zrm(syllable)
    return zrm if len(zrm) == 2 and zrm.isascii() and zrm.isalpha() else ""


def _parse_line(line: str) -> tuple[str, str, int] | None:
    fields = line.rstrip("\r\n").split("\t")
    if len(fields) < 3 or not _WORD.fullmatch(fields[0]):
        return None
    word, pinyin, weight = fields[:3]
    syllables = pinyin.lower().split()
    weight = weight.strip()
    if len(syllables) != len(word) or not weight.isdecimal() or len(weight) > 12:
        return None
    code = "".join(map(_encode, syllables))
    if len(code) != 2 * len(word):
        return None
    return code, word, int(weight)


def _pack_shard(rows: list[tuple[str, str, int]]) -> tuple[int, int, bytes]:
    words: dict[str, dict[str, int]] = defaultdict(dict)
    prefixes: dict[str, int] = {}
    for code, word, weight in rows:
        grouped = words[code]
        grouped[word] = max(weight, grouped.get(word, 0))
        for end in range(3, len(code), 2):
            prefix = code[:end]
            prefixes[prefix] = max(prefixes.get(prefix, 0), weight)
    with io.StringIO() as out:
        out.write("\n")
        for code in sorted(words):
            # Stable ties follow Rime dictionary order. Both word and code are allowlisted.
            # Keep the first two three-slot pages. The decoder still uses
            # the top weight, while the scorer may recover a strong second-page word.
            top = sorted(words[code].items(), key=lambda item: -item[1])[:6]
            values = ",".join('%s:%d' % pair for pair in top)
            out.write(f"{code}\t{values}\n")
        for prefix in sorted(prefixes):
            out.write(f"{prefix}\t{prefixes[prefix]}\n")
        return len(words), len(prefixes), out.getvalue().encode("utf-8")


def _guard_bitmap(buckets: dict[str, list[tuple[str, str, int]]], extension: Path | None) -> bytearray:
    """Protect a five-key prefix when committing its first four keys can lose
    a three-character word. The extension supplies evidence, never rank weights.
    """
    two = {code for block in buckets.values() for code, _, _ in block if len(code) == 4}
    first = {k: chars[0] for k, chars in load_syllable_chars().items() if chars}
    if not first:
        raise ValueError("Missing syllable frequency table")
    bits = bytearray((26**5 + 7) // 8)

    def mark(code: str, word: str, weight: int) -> None:
        if len(code) != 6 or weight < 100 or code[:4] not in two or first.get(code[4:]) == word[-1]:
            return
        # Most significant letter first, least significant bit first in each byte.
        pos = 0
        for letter in code[:5]:
            pos = pos * 26 + ord(letter) - ord("a")
        bits[pos // 8] |= 1 << (pos % 8)

    for block in buckets.values():
        for row in block:
            mark(*row)
    if extension is not None:
        with extension.open("r", encoding="utf-8-sig") as source:
            for line in source:
                if line.find("\t") == 3:
                    row = _parse_line(line)
                    if row:
                        mark(*row)
    return bits


def build_lexicon(dictionary: Path, output: Path, extension: Path | None = None) -> dict[str, int]:
    """Write a complete set of aa-zz shards after validating the input, with no network I/O."""
    buckets: dict[str, list[tuple[str, str, int]]] = defaultdict(list)
    with dictionary.open("r", encoding="utf-8-sig") as source:
        for line in source:
            row = _parse_line(line)
            if row:
                buckets[row[0][:2]].append(row)
    if not buckets:
        raise ValueError("No 2–4 character entries found. Expected word, pinyin and weight separated by tabs.")
    if extension is None and dictionary.name == "base.dict.yaml":
        neighbor = dictionary.with_name("ext.dict.yaml")
        if neighbor.is_file():
            extension = neighbor
    guard = _guard_bitmap(buckets, extension)
    output.mkdir(parents=True, exist_ok=True)
    total = {"rows": sum(map(len, buckets.values())), "codes": 0, "prefixes": 0}
    total["guarded"] = sum(b.bit_count() for b in guard)
    # One atomic file keeps all syllable blocks on the same version. Length
    # prefixes let Lua read them in bulk before the first keystroke.
    with tempfile.TemporaryDirectory(dir=output) as temporary:
        path = Path(temporary) / "zrm.idx"
        with path.open("wb") as out:
            out.write(b"RimeFlow-2\n")
            for initial in sorted(buckets):
                codes, prefixes, block = _pack_shard(buckets.pop(initial))
                out.write(f"{initial} {len(block)}\n".encode("ascii"))
                out.write(block)
                total["codes"] += codes
                total["prefixes"] += prefixes
        mask = Path(temporary) / "guard5.bin"
        mask.write_bytes(guard)
        os.replace(path, output / path.name)
        os.replace(mask, output / mask.name)
    return total


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dict", dest="dictionary", type=Path, required=True, help="rime-ice cn_dicts/base.dict.yaml")
    parser.add_argument("--ext", type=Path, help="Optional extension (auto-detect next to base.dict.yaml)")
    parser.add_argument("--output", type=Path, required=True, help="Directory for zrm.idx and guard5.bin")
    args = parser.parse_args()
    try:
        report = build_lexicon(args.dictionary, args.output, args.ext)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print("Lexicon built: {rows} rows, {codes} exact codes, {prefixes} prefixes, "
          "{guarded} protected prefixes.".format(**report))


if __name__ == "__main__":
    main()
