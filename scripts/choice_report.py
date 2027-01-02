"""Local, read-only report on confirmed menu choices. No text or codes in output."""
import argparse
from collections import Counter
import json
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.feedback import comparisons


def summarize(samples):
    counts = Counter()
    selected = {}
    for sample in samples:
        counts["observed"] += 1
        counts[sample["outcome"]] += 1
        for row in comparisons([sample]):
            counts["usable"] += 1
            selected.setdefault(row["code"],set()).add(row["selected"])
            if row["page"] != 0:
                counts["later_page"] += 1
                continue
            # Comparing the original top position with the displayed top is
            # meaningful only for the first page with an exact native selection.
            shown = sample["display"].get("first")
            if shown not in row["candidates"]:
                continue
            counts["comparable"] += 1
            before = row["selected"] == row["original"][0]
            after = row["selected"] == shown
            counts["native_first"] += int(before)
            counts["displayed_first"] += int(after)
            if row["reason"] == "whole_word" and shown != row["original"][0]:
                counts["model_promotions"] += 1
                counts["to_selected"] += int(after)
                counts["away_from_selected"] += int(before)
    keys = ("observed kept edited replaced usable later_page comparable native_first "
            "displayed_first model_promotions to_selected away_from_selected")
    return {**{k:counts[k] for k in keys.split()},
            "codes_with_multiple_selections":sum(len(words)>1 for words in selected.values())}


def read_report(path: Path):
    # A missing database must not be created or migrated.
    con = sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)
    try:
        rows = con.execute("SELECT data_json FROM choice_samples ORDER BY id")
        return summarize(json.loads(row[0]) for row in rows)
    finally:
        con.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True, help="Explicit 2.1 database path")
    args = parser.parse_args()
    try:
        print(json.dumps(read_report(args.db), indent=2))
    except (sqlite3.Error, ValueError, KeyError):
        parser.error("Cannot read 2.1 choice samples. Check the database path and format.")
