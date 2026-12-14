"""Compare Benchmark 3 arms on matched first-pass grades."""

import argparse
import sys
from itertools import combinations
from pathlib import Path

from evals.capability import b3_manifest
from evals.capability.commands import B3_ARMS
from evals.capability.design_b3 import B3, R8_POOLS
from evals.capability.tasks import Record, read_jsonl


def split_crawl4ai(runs: list[dict[str, object]]) -> dict[str, list[str]]:
    flagged: list[str] = []
    plain: list[str] = []
    for run in runs:
        if run.get("arm") != "cc_crawl4ai":
            continue
        bucket = flagged if run.get("crawl4ai_stealth") else plain
        bucket.append(str(run.get("id", "")))
    return {"with_stealth_fields": flagged, "without_stealth_fields": plain}


type Scores = dict[str, dict[str, Record]]


def _grounded(grade: Record) -> str:
    value = grade.get("grounded")
    return str(value).lower() if isinstance(value, bool) else "unknown"


def _pairs(scores: Scores) -> list[str]:
    counts = ["A\tB\tn\tboth_correct\tonly_A\tonly_B\tboth_wrong"]
    details = ["id\tA\tB\tonly_correct\tA_grounded\tB_grounded"]
    for a, b in combinations((arm for arm in B3_ARMS if arm in scores), 2):
        left, right = scores[a], scores[b]
        matched = left.keys() & right.keys()
        both = only_a = only_b = neither = 0
        for task in sorted(matched):
            x, y = left[task], right[task]
            correct_a, correct_b = x["outcome"] == "CORRECT", y["outcome"] == "CORRECT"
            if correct_a == correct_b:
                both += correct_a
                neither += not correct_a
                continue
            only_a += correct_a
            only_b += correct_b
            winner = "A" if correct_a else "B"
            details.append(f"{task}\t{a}\t{b}\t{winner}\t{_grounded(x)}\t{_grounded(y)}")
        counts.append(f"{a}\t{b}\t{len(matched)}\t{both}\t{only_a}\t{only_b}\t{neither}")
    return [*counts, "", *details]


def _r8_pools(draw: list[Record]) -> dict[str, str]:
    pools = {}
    for event in draw:
        if event.get("row") != "R8" or event.get("decision") != "kept":
            continue
        ordinal = event.get("ordinal")
        if not isinstance(ordinal, int) or event.get("pool") not in R8_POOLS:
            raise ValueError("invalid R8 keep in draw")
        task = f"R8-{ordinal:02d}"
        if task in pools:
            raise ValueError(f"duplicate keep for {task}")
        pools[task] = event["pool"]
    return pools


def _in_row(grade: Record, row: str, pools: dict[str, str] | None) -> bool:
    if "/" not in row:
        return bool(grade["row"] == row)
    base, pool = row.split("/", 1)
    return grade["row"] == base and pools is not None and pools.get(grade["id"]) == pool


def _rows(scores: Scores, pools: dict[str, str] | None = None) -> list[str]:
    lines = ["row\tarm\tdefault\tn\tarm_correct\tdefault_correct\twins\tlosses"]
    extra = [f"R8/{pool}" for pool in R8_POOLS] if pools is not None else []
    for row in [*B3, *extra]:
        for arm in B3_ARMS:
            mine = {i: g for i, g in scores.get(arm, {}).items() if _in_row(g, row, pools)}
            if not mine or arm.endswith("_default"):
                continue
            default = arm.split("_", 1)[0] + "_default"
            baseline = scores.get(default, {})
            paired = mine.keys() & baseline.keys()
            a = {i for i in paired if mine[i]["outcome"] == "CORRECT"}
            b = {i for i in paired if baseline[i]["outcome"] == "CORRECT"}
            lines.append(
                f"{row}\t{arm}\t{default}\t{len(paired)}\t{len(a)}\t{len(b)}\t"
                f"{len(a - b)}\t{len(b - a)}"
            )
    return lines


def analyze(
    grades: list[Record], *, exclude_flagged: bool = False, draw: list[Record] | None = None
) -> str:
    """Paired results per row; with the R8 draw log, the original and reserve lists apart."""
    pools = _r8_pools(draw) if draw is not None else None
    first = [g for g in grades if g["row"] in B3 and g["arm"] in B3_ARMS and g.get("pass", 1) == 1]
    if len({g.get("tasks_sha256") for g in first}) > 1:
        raise ValueError("grades refer to different task files")
    scores: Scores = {}
    for grade in first:
        arm, task = grade["arm"], grade["id"]
        if reason := b3_manifest.grade_error(grade):
            raise ValueError(f"{reason} for {task} {arm}")
        if exclude_flagged and arm == "cc_crawl4ai" and grade.get("crawl4ai_stealth"):
            continue
        answers = scores.setdefault(arm, {})
        if task in answers:
            raise ValueError(f"duplicate grade for {task} {arm}")
        if pools is not None and grade["row"] == "R8" and task not in pools:
            raise ValueError(f"missing R8 keep for {task}")
        answers[task] = grade
    return "\n".join([*_rows(scores, pools), "", *_pairs(scores)])


def _selected(
    tasks: Path | None, runs: Path | None, grades: list[Record], *, partial: bool
) -> list[Record]:
    if tasks is None or runs is None:
        if not partial or tasks is not None or runs is not None:
            raise ValueError("supply --tasks and --runs to check completeness, or use --partial")
        print("Partial analysis from grades only. Runs and schedule unchecked.", file=sys.stderr)
        return [g for g in grades if not b3_manifest.grade_error(g)]
    manifest = b3_manifest.check(tasks, runs, grades)
    if manifest.problems:
        summary = f"incomplete manifest ({len(manifest.problems)} problems): {manifest.problems[0]}"
        if not partial:
            raise ValueError(f"{summary}. Run b3_manifest for all keys or use --partial.")
        print(f"Partial analysis, {summary}", file=sys.stderr)
    matched = manifest.runs & manifest.grades
    return [g | {"row": manifest.rows[g["id"]]} for g in grades if b3_manifest.key(g) in matched]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tasks", type=Path, help="tasks in draw order")
    parser.add_argument("--runs", type=Path, help="runs from both passes")
    parser.add_argument("--grades", type=Path, required=True, help="adjudicated task grades JSONL")
    parser.add_argument("--partial", action="store_true", help="allow incomplete matched pairs")
    parser.add_argument("--draw", type=Path, help="public draw.jsonl for separate R8 pool scores")
    parser.add_argument("--exclude-flagged-crawl4ai", action="store_true")
    args = parser.parse_args()
    try:
        grades = _selected(args.tasks, args.runs, read_jsonl(args.grades), partial=args.partial)
        draw = read_jsonl(args.draw) if args.draw else None
        print(analyze(grades, exclude_flagged=args.exclude_flagged_crawl4ai, draw=draw))
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
