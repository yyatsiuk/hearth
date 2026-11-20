"""Recount a reader comparison's headline numbers from its per-case CSV alone.

    uv run python evals/tools/recount_comparison.py evals/reader-comparison/2026-11-17.csv

Needs no case definitions, so it still works after cases change or leave the suite. A shared
expected read is a case that every reader attempted and that expects readable content (its
`full_pass` cell is filled for every reader). Prints, per reader: shared expected reads,
pages that returned text, full passes, mean required-passage recall and median duration.
"""

import csv
import sys
from collections import defaultdict
from pathlib import Path
from statistics import mean, median


def recount(path: Path) -> list[str]:
    rows: dict[str, dict[str, dict[str, str]]] = defaultdict(dict)
    with path.open(newline="", encoding="utf-8") as stream:
        for row in csv.DictReader(stream):
            rows[row["reader"]][row["case_id"]] = row
    cases = set.intersection(*(set(by_case) for by_case in rows.values()))
    shared = sorted(
        case
        for case in cases
        if all(by_case[case]["status"] and by_case[case]["full_pass"] for by_case in rows.values())
    )
    lines = ["reader | shared expected reads | returned | full passes | recall | median ms"]
    for reader, by_case in rows.items():
        picked = [by_case[case] for case in shared]
        lines.append(
            f"{reader} | {len(picked)} | {sum(r['returned'] == 'True' for r in picked)}"
            f" | {sum(r['full_pass'] == 'True' for r in picked)}"
            f" | {100 * mean(float(r['recall']) for r in picked):.1f}%"
            f" | {median(float(r['ms']) for r in picked)}"
        )
    return lines


if __name__ == "__main__":
    print("\n".join(recount(Path(sys.argv[1]))))
