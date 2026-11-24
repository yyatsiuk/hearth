"""Reproduce the by-cause baseline, cost and paired, same-build noise tables offline."""

from __future__ import annotations

import argparse
import json
from datetime import date
from pathlib import Path

from real_tasks import HARD, Record, digest, panel, score_table


def check_run(run: Record, noise: bool) -> None:
    expected = panel(date.fromisoformat(run["started"][:10]), noise, hard=True)
    if run["panel_sha256"] != digest((HARD / "questions.jsonl").read_bytes()):
        raise ValueError("Run belongs to a different panel definition")
    if [r["id"] for r in run["rows"]] != [r["id"] for r in expected]:
        raise ValueError("Run does not contain the expected active questions in order")
    for row, case in zip(run["rows"], expected, strict=True):
        case_hash = digest(json.dumps(case, sort_keys=True).encode())
        if row["question_hash"] != case_hash or row["cause"] != case["cause"]:
            raise ValueError(f"Changed question or cause for {row['id']}")


def is_correct(row: Record) -> bool:
    return row["grade"] == "CORRECT"


def costs(run: Record, name: str) -> None:
    rows, grades = run["rows"], run["grader_calls"]
    combined = rows + grades
    print(
        f"| {name} | {sum(map(is_correct, rows))}/{len(rows)} | "
        f"{sum(len(r['tools']) for r in rows)} | {len(grades)} | "
        f"{sum(r['tokens_in'] for r in combined):,} | "
        f"{sum(r['tokens_out'] for r in combined):,} | "
        f"${sum(r['cost'] for r in rows):.4f} | ${sum(r['cost'] for r in grades):.4f} | "
        f"${sum(r['cost'] for r in combined):.4f} | {run['elapsed_s'] / 60:.2f} |"
    )


def tables(full: Record, a: Record, b: Record) -> None:
    runs = [full, a, b]
    for key in ("revision", "model", "grader", "protocol", "panel_sha256"):
        if len({r[key] for r in runs}) != 1:
            raise ValueError(f"Runs differ on {key}")
    for i, run in enumerate(runs):
        check_run(run, noise=i != 0)
    score_table(full["rows"])
    print(
        "\n| Run | Correct | Calls | Grader calls | Input tokens | Output tokens | Answer USD | Grade USD | Total USD | Minutes |"
    )
    print("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for run, name in zip(runs, ["Full", "Repeat A", "Repeat B"], strict=True):
        costs(run, name)
    print("\n| Paired result | Count | IDs changing correctness |\n|---|---:|---|")
    pairs = list(zip(a["rows"], b["rows"], strict=True))
    for old, new in ((True, True), (False, False), (False, True), (True, False)):
        ids = [x["id"] for x, y in pairs if (is_correct(x), is_correct(y)) == (old, new)]
        label = {True: "correct", False: "miss"}
        names = ", ".join(ids) if old != new and ids else "—"
        print(f"| {label[old]} → {label[new]} | {len(ids)} | {names} |")


def main() -> None:
    args = argparse.ArgumentParser(description=__doc__)
    for label in ("baseline", "repeat_a", "repeat_b"):
        args.add_argument(label, type=Path)
    paths = args.parse_args()
    tables(
        *(json.loads(path.read_text()) for path in (paths.baseline, paths.repeat_a, paths.repeat_b))
    )


if __name__ == "__main__":
    main()
