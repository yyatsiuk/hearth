"""Apply the twelve-task mode rule and project the budget before any scored run."""

import argparse
import json
from collections import Counter
from pathlib import Path
from statistics import mean

from evals.capability.analyze_data import ROWS
from evals.capability.commands import ARMS
from evals.capability.tasks import Record, read_jsonl


def projection(grades: list[Record]) -> Record:
    arms = (*ARMS, "cx_cached")
    ids = {r["id"] for r in grades}
    rows = Counter({r["id"]: r["row"] for r in grades}.values())
    if (
        len(ids) != 12
        or set(rows) != set(ROWS)
        or rows["A1"] != 2
        or len(grades) != 72
        or {(r["id"], r["arm"]) for r in grades} != {(i, a) for i in ids for a in arms}
        or any(
            r["pass"] != 1
            or not r["valid"]
            or r["outcome"] not in {"CORRECT", "WRONG", "NO ANSWER"}
            for r in grades
        )
    ):
        raise ValueError("need every adjudicated first-pass arm on the twelve pilot tasks")
    counts = {
        arm: sum(r["outcome"] == "CORRECT" for r in grades if r["arm"] == arm) for arm in arms
    }
    mode = "cached" if counts["cx_cached"] - counts["cx_builtin"] >= 2 else "live"
    metrics: Record = {}
    for arm in ARMS:
        actual = "cx_cached" if arm == "cx_builtin" and mode == "cached" else arm
        data = [r for r in grades if r["arm"] == actual]
        a_per_row = 100 if arm in ("cc_builtin", "cc_hearth") else 50
        weights = {row: a_per_row if row.startswith("A") else 10 for row in ROWS}
        metrics[arm] = {"scored_runs": sum(weights.values()), "row_weights": weights}
        for key in ("seconds", "total_tokens", "cost_usd"):
            known = [r[key] for r in data if r.get(key) is not None]
            metrics[arm][key] = {
                "observed_n": len(known),
                "mean": mean(known) if known else None,
                "projection": sum(
                    weight * mean(r[key] for r in data if r["row"] == row)
                    for row, weight in weights.items()
                )
                if len(known) == 12
                else None,
            }
    return {
        "search_mode": mode,
        "live_correct": counts["cx_builtin"],
        "cached_correct": counts["cx_cached"],
        "scored_arms": metrics,
        "planned_runs": 1150,
        "minimum_inter_arm_seconds": 21 * 1147,
        "scope": "Scored arms only. Add build, memory screens, grading and private reviews.",
    }


def no_tool_usage(records: list[Record]) -> Record:
    """Usage per tool-free role vendor: authors and graders, and the Opus adjudicator."""
    usage: Record = {}
    for vendor in sorted({r["vendor"] for r in records}):
        group = [r for r in records if r["vendor"] == vendor]
        usage[vendor] = {
            "calls": len(group),
            "dispositions": dict(Counter(r.get("disposition", "unknown") for r in group)),
            "known_token_rows": sum(r["total_tokens"] is not None for r in group),
            "known_cost_rows": sum(r["cost_usd"] is not None for r in group),
            "seconds": sum(r["seconds"] for r in group),
            "tokens": sum(r["total_tokens"] for r in group)
            if all(r["total_tokens"] is not None for r in group)
            else None,
            "reported_usd": sum(r["cost_usd"] for r in group)
            if all(r["cost_usd"] is not None for r in group)
            else None,
        }
    return usage


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("grades", type=Path)
    p.add_argument("--no-tool-usage", type=Path, required=True)
    args = p.parse_args()
    result = projection(read_jsonl(args.grades))
    result["pilot_no_tool_usage"] = no_tool_usage(read_jsonl(args.no_tool_usage))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
