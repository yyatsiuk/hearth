"""Recount the published runs, or analyze one new outcome CSV."""

import argparse
import statistics
import sys
from collections.abc import Sequence
from math import comb
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from evals.neutral.outcomes import Outcome, read_csv
from evals.neutral.sample import KIT, SETS, load_sample

ARMS = (
    "hearth",
    "builtin",
    "oss",
    "none",
    "tavily",
    "hearth_core",
    "hearth_research",
    "hearth_small",
    "firecrawl",
)
REPEATED = ("hearth", "builtin", "oss")


def sign_test(wins: int, losses: int) -> float:
    """Exact two-sided test, conditional on the discordant pairs."""
    n = wins + losses
    tail = sum(comb(n, i) for i in range(min(wins, losses) + 1))
    return min(1.0, 2 * tail / (1 << n))


def line(*values: object) -> str:
    return "| " + " | ".join(map(str, values)) + " |"


def arm_table(rows: list[Outcome]) -> str:
    lines = [
        line("Arm", "Questions", "Correct", "Wrong", "No answer", "Calls/q", "Input/q", "Median s")
    ]
    for arm in ARMS:
        if not (mine := [r for r in rows if r.arm == arm]):
            continue
        calls = [r.tool_calls for r in mine if r.tool_calls is not None]
        tokens = [r.input_tokens for r in mine if r.input_tokens is not None]
        secs = [r.seconds for r in mine if r.seconds is not None]
        lines.append(
            line(
                arm,
                len(mine),
                sum(r.correct for r in mine),
                sum(r.verdict == "INCORRECT" for r in mine),
                sum(r.verdict == "NOT_ATTEMPTED" for r in mine),
                f"{statistics.mean(calls):.2f}" if calls else "—",
                f"{statistics.mean(tokens):,.0f}" if tokens else "—",
                f"{statistics.median(secs):.1f}" if secs else "—",
            )
        )
    return "\n".join(lines)


def set_table(rows: list[Outcome], arms: Sequence[str]) -> str:
    lines = [line("Set", "Questions", *arms)]
    for name in SETS:
        group = [r for r in rows if r.set == name and r.arm in arms]
        if not group:
            continue
        total = len({r.id for r in group})
        cells = []
        for arm in arms:
            mine = [r for r in group if r.arm == arm]
            correct = sum(r.correct for r in mine)
            cells.append(str(correct) if len(mine) == total else f"{correct}/{len(mine)}")
        lines.append(line(name, total, *cells))
    return "\n".join(lines)


def paired_counts(
    left: list[Outcome], right: list[Outcome], left_arm: str, right_arm: str
) -> tuple[int, int, int, int]:
    a = {r.id: r.correct for r in left if r.arm == left_arm}
    b = {r.id: r.correct for r in right if r.arm == right_arm}
    pairs = [(a[i], b[i]) for i in a.keys() & b.keys()]
    return (
        pairs.count((True, True)),
        pairs.count((True, False)),
        pairs.count((False, True)),
        pairs.count((False, False)),
    )


def paired_line(left: list[Outcome], right: list[Outcome], left_arm: str, right_arm: str) -> str:
    both, wins, losses, neither = paired_counts(left, right, left_arm, right_arm)
    return line(
        right_arm,
        both + wins + losses + neither,
        both,
        wins,
        losses,
        neither,
        f"{sign_test(wins, losses):.3f}",
    )


def repeat_table(runs: list[list[Outcome]]) -> str:
    lines = [line("Arm", "Correct by run", "Spread", "Changed questions", "Median s by run")]
    for arm in REPEATED:
        series = [{r.id: r for r in rows if r.arm == arm} for rows in runs]
        if not any(series):
            continue
        if any(s.keys() != series[0].keys() for s in series):
            raise ValueError(f"{arm}: repeats must contain the same core questions")
        counts = [sum(r.correct for r in s.values()) for s in series]
        flips = sum(len({s[i].correct for s in series}) > 1 for i in series[0])
        seconds = [[r.seconds for r in s.values() if r.seconds is not None] for s in series]
        lines.append(
            line(
                arm,
                ", ".join(map(str, counts)),
                max(counts) - min(counts),
                flips,
                ", ".join(f"{statistics.median(v):.1f}" if v else "—" for v in seconds),
            )
        )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "run", nargs="?", type=Path, help="new outcome CSV (default: published runs)"
    )
    parser.add_argument("--repeat", action="append", type=Path, help="another core run, in order")
    parser.add_argument("--later", type=Path, help="later hearth build to pair with run 1")
    args = parser.parse_args()
    results = KIT / "results"
    rows = read_csv(args.run or results / "run1.csv")
    if not args.run:
        print("Run 1. Firecrawl exhausted its keyless allowance and has no published score.")
        rows = [r for r in rows if r.arm != "firecrawl"]
    print(arm_table(rows))
    print("\nCorrect by set")
    arms = [a for a in (ARMS if args.run else ARMS[:4]) if any(r.arm == a for r in rows)]
    print(set_table(rows, arms or list(dict.fromkeys(r.arm for r in rows))))
    core_ids = {s.id for s in load_sample() if s.core}
    core = [r for r in rows if r.id in core_ids]
    if core:
        print("\nCore\n" + arm_table(core))
    heading = line("Rival", "Shared", "Both right", "hearth only", "Rival only", "Neither", "p")
    if any(r.arm == "hearth" for r in rows):
        print("\nPaired with hearth\n" + heading)
        for arm in ARMS[1:]:
            if any(r.arm == arm for r in rows):
                print(paired_line(rows, rows, "hearth", arm))
    repeats = args.repeat or (
        [] if args.run else [results / "repeat2.csv", results / "repeat3.csv"]
    )
    if repeats:
        print(
            "\nCore repeats\n"
            + repeat_table(
                [core, *[[r for r in read_csv(path) if r.id in core_ids] for path in repeats]]
            )
        )
    later = args.later or (None if args.run else results / "later.csv")
    if later:
        new = read_csv(later)
        print("\nLater build\n" + arm_table(new))
        print("\nLater hearth paired with run 1\n" + heading)
        for arm in ("hearth", "builtin"):
            print(paired_line(new, rows, "hearth", arm))


if __name__ == "__main__":
    main()
