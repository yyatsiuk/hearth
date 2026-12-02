"""Recount interleaved panel runs and the paired second observations, offline."""

from __future__ import annotations

import argparse
import json
from datetime import date
from itertools import combinations
from math import comb
from pathlib import Path
from statistics import mean, median

from real_tasks import default_panel, digest, panel, require_panel
from real_tasks_agent import Record


def read_arm(directory: Path, arm: str, panel_dir: Path, repeat: bool) -> Record:
    run: Record = json.loads((directory / arm / "run.json").read_text())
    cases = panel(panel_dir, date.fromisoformat(run["started"][:10]), repeat)
    expected = [(c["id"], digest(json.dumps(c, sort_keys=True).encode())) for c in cases]
    actual = [(r["id"], r["question_hash"]) for r in run["rows"]]
    panel_path = require_panel(panel_dir)
    if (
        actual != expected
        or run["arm"] != arm
        or run["protocol"] != 3
        or run["panel_sha256"] != digest(panel_path.read_bytes())
    ):
        raise ValueError(f"Unpaired cases or protocol in {directory / arm}")
    if arm == "hearth":
        # Original runs used all. The manifest also survives an interruption before grading.
        manifest_path = directory / "manifest.json"
        if manifest_path.exists():
            selected = json.loads(manifest_path.read_text()).get("hearth_tools", "all")
            if run.setdefault("hearth_tools", selected) != selected:
                raise ValueError("Saved hearth tool set differs from the manifest")
        else:
            run.setdefault("hearth_tools", "all")
    return run


def correct(row: Record) -> bool:
    return bool(row["grade"] == "CORRECT")


def stats(rows: list[Record]) -> str:
    return (
        f"{sum(map(correct, rows))}/{len(rows)} | {sum(len(r['tools']) for r in rows)} | "
        f"{sum(r['tokens_in'] for r in rows):,} | {mean(r['seconds'] for r in rows):.2f} | "
        f"{median(r['seconds'] for r in rows):.2f} | {sum(r['cost'] for r in rows):.4f}"
    )


def exact_p(wins: int, losses: int) -> float:
    """Two-sided exact paired sign test using discordant observations only."""
    n = wins + losses
    return min(1.0, 2 * sum(comb(n, i) for i in range(min(wins, losses) + 1)) / (1 << n))


def paired_table(groups: dict[str, list[Record]]) -> None:
    print("\n| Pair | First only | Second only | Both right | Both missed | Exact paired p |")
    print("|---|---:|---:|---:|---:|---:|")
    for a, b in combinations(groups, 2):
        pairs = []
        for x, y in zip(groups[a], groups[b], strict=True):
            if (x["question_hash"], x["started_question"]) != (
                y["question_hash"],
                y["started_question"],
            ):
                raise ValueError("Answers differ on question or timestamp")
            pairs.append((correct(x), correct(y)))
        wins, losses = (pairs.count(k) for k in ((True, False), (False, True)))
        print(
            f"| {a} / {b} | {wins} | {losses} | {pairs.count((True, True))} | "
            f"{pairs.count((False, False))} | {exact_p(wins, losses):.5f} |"
        )


def tables(base: Path, arms: list[str], panels: dict[str, Path], full_only: bool = False) -> None:
    revisions = set()
    hearth_tools = set()
    combined: dict[str, list[Record]] = {arm: [] for arm in arms}
    for label in ("real", "hard"):
        runs = {}
        for repeat in (False,) if full_only else (False, True):
            name = label + ("-repeat" if repeat else "")
            group = {a: read_arm(base / name, a, panels[label], repeat) for a in arms}
            runs[repeat] = group
            if "hearth" in group:
                hearth_tools.add(group["hearth"]["hearth_tools"])
                if len(hearth_tools) > 1:
                    raise ValueError("Runs differ on the hearth tool set")
            for r in group.values():
                revisions.add((r["revision"], r["protocol"], r["model"], r["grader"]))
            if len(revisions) != 1:
                raise ValueError("Runs differ on revision, protocol, answerer or grader")
            if len({r["started"] for r in group.values()}) != 1:
                raise ValueError("Arms came from separate invocations")
            print(f"\n## {name}\n")
            print("| Group | Arm | Correct | Calls | Input | Mean s/Q | Median s/Q | Answer USD |")
            print("|---|---|---:|---:|---:|---:|---:|---:|")
            for arm, run in group.items():
                rows = run["rows"]
                if full_only:
                    combined[arm].extend(rows)
                print(f"| All | {arm} | {stats(rows)} |")
            for key in ("domain", "cause") if label == "hard" else ("domain",):
                for value in sorted({r[key] for r in group[arms[0]]["rows"]}):
                    for arm, run in group.items():
                        print(
                            f"| {value} | {arm} | {stats([r for r in run['rows'] if r[key] == value])} |"
                        )
            print(
                "\n| Arm | Answer USD | Grading USD | Combined Claude USD | Combined input | Combined output |"
            )
            print("|---|---:|---:|---:|---:|---:|")
            for arm, run in group.items():
                rows, grades = run["rows"], run["grader_calls"]
                answer_cost, grade_cost = (sum(r["cost"] for r in rs) for rs in (rows, grades))
                print(
                    f"| {arm} | {answer_cost:.4f} | {grade_cost:.4f} | {answer_cost + grade_cost:.4f} | "
                    f"{sum(r['tokens_in'] for r in rows + grades):,} | {sum(r['tokens_out'] for r in rows + grades):,} |"
                )
            paired_table({a: r["rows"] for a, r in group.items()})
        if full_only:
            continue
        print("\n| Arm | Subset first | Subset second | Gained | Lost | IDs that flipped |")
        print("|---|---:|---:|---:|---:|---|")
        for a in arms:
            before = {r["id"]: r for r in runs[False][a]["rows"]}
            second = runs[True][a]["rows"]
            gained = [r["id"] for r in second if correct(r) and not correct(before[r["id"]])]
            lost = [r["id"] for r in second if not correct(r) and correct(before[r["id"]])]
            print(
                f"| {a} | {sum(correct(before[r['id']]) for r in second)}/{len(second)} | "
                f"{sum(map(correct, second))}/{len(second)} | {len(gained)} | {len(lost)} | "
                f"{', '.join(['+' + k for k in gained] + ['-' + k for k in lost]) or '—'} |"
            )

        print(
            "\n| Fixed subset | Arm | Correct | Calls | Input | Mean s/Q | Median s/Q | Answer USD |"
        )
        print("|---|---|---:|---:|---:|---:|---:|---:|")
        for a in arms:
            first_by_id = {r["id"]: r for r in runs[False][a]["rows"]}
            second = runs[True][a]["rows"]
            first = [first_by_id[r["id"]] for r in second]
            print(f"| First | {a} | {stats(first)} |")
            print(f"| Second | {a} | {stats(second)} |")
    if full_only:
        print("\n## Both panels\n")
        print("| Arm | Correct | Calls | Input | Mean s/Q | Median s/Q | Answer USD |")
        print("|---|---:|---:|---:|---:|---:|---:|")
        for arm, rows in combined.items():
            print(f"| {arm} | {stats(rows)} |")
        paired_table(combined)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path)
    parser.add_argument("--arms", nargs="+", default=["hearth", "tavily", "ddg"])
    parser.add_argument(
        "--full-only", action="store_true", help="Recount two full panels without repeats"
    )
    parser.add_argument("--real-panel", type=Path, default=default_panel(hard=False))
    parser.add_argument("--hard-panel", type=Path, default=default_panel(hard=True))
    args = parser.parse_args()
    tables(args.base, args.arms, {"real": args.real_panel, "hard": args.hard_panel}, args.full_only)
