"""Count first-pass benchmark 3 grades and paired wins and losses against each default."""

import argparse
from pathlib import Path

from evals.capability.commands import B3_ARMS
from evals.capability.design_b3 import B3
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


def analyze(grades: list[Record], *, exclude_flagged: bool = False) -> str:
    first = [g for g in grades if g["row"] in B3 and g["arm"] in B3_ARMS and g.get("pass", 1) == 1]
    if len({g.get("tasks_sha256") for g in first}) > 1:
        raise ValueError("grades refer to different task files")
    flagged = set(split_crawl4ai(first)["with_stealth_fields"]) if exclude_flagged else set()
    scores: dict[tuple[str, str], dict[str, bool]] = {}
    for grade in first:
        row, arm, task = grade["row"], grade["arm"], grade["id"]
        if grade.get("valid", True) is not True or grade.get("outcome") not in (
            "CORRECT",
            "WRONG",
            "NO ANSWER",
        ):
            raise ValueError(f"invalid or pending outcome for {task} {arm}")
        if arm == "cc_crawl4ai" and task in flagged:
            continue
        answers = scores.setdefault((row, arm), {})
        if task in answers:
            raise ValueError(f"duplicate grade for {task} {arm}")
        answers[task] = grade["outcome"] == "CORRECT"

    lines = ["row\tarm\tcorrect/N\tdefault\tpaired\twins\tlosses"]
    for row in B3:
        for arm in B3_ARMS:
            if not (mine := scores.get((row, arm))):
                continue
            default = arm.split("_", 1)[0] + "_default"
            baseline = scores.get((row, default), {})
            paired = mine.keys() & baseline.keys()
            wins = sum(mine[i] and not baseline[i] for i in paired)
            losses = sum(baseline[i] and not mine[i] for i in paired)
            lines.append(
                f"{row}\t{arm}\t{sum(mine.values())}/{len(mine)}\t{default}\t"
                f"{len(paired)}\t{wins}\t{losses}"
            )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--grades", type=Path, required=True, help="adjudicated task grades JSONL")
    parser.add_argument("--exclude-flagged-crawl4ai", action="store_true")
    args = parser.parse_args()
    try:
        print(analyze(read_jsonl(args.grades), exclude_flagged=args.exclude_flagged_crawl4ai))
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
