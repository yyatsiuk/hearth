"""Reproduce the by-cause baseline, cost and paired, same-build noise tables offline."""

from __future__ import annotations

import argparse
import json
from datetime import date
from pathlib import Path

from real_tasks import default_panel, digest, locate, panel, require_panel, score_table
from real_tasks_agent import Record


def check_run(run: Record, noise: bool, directory: Path) -> None:
    expected = panel(directory, date.fromisoformat(run["started"][:10]), noise)
    if run["panel_sha256"] != digest(require_panel(directory).read_bytes()):
        raise ValueError("Run belongs to a different panel definition")
    if [r["id"] for r in run["rows"]] != [r["id"] for r in expected]:
        raise ValueError("Run does not contain the expected active questions in order")
    for row, case in zip(run["rows"], expected, strict=True):
        case_hash = digest(json.dumps(case, sort_keys=True).encode())
        if row["question_hash"] != case_hash or row["cause"] != case["cause"]:
            raise ValueError(f"Changed question or cause for {row['id']}")


def is_correct(row: Record) -> bool:
    return bool(row["grade"] == "CORRECT")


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


def tables(full: Record, a: Record, b: Record, directory: Path) -> None:
    runs = [full, a, b]
    for key in ("revision", "model", "grader", "protocol", "panel_sha256"):
        if len({r[key] for r in runs}) != 1:
            raise ValueError(f"Runs differ on {key}")
    for i, run in enumerate(runs):
        check_run(run, noise=i != 0, directory=directory)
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
        args.add_argument(label, type=Path, help="A saved run, or its name in the panel directory")
    args.add_argument("--panel", type=Path, default=default_panel(hard=True))
    paths = args.parse_args()
    runs = (paths.baseline, paths.repeat_a, paths.repeat_b)
    full, repeat_a, repeat_b = (json.loads(locate(path, paths.panel).read_text()) for path in runs)
    tables(full, repeat_a, repeat_b, directory=paths.panel)


if __name__ == "__main__":
    main()
