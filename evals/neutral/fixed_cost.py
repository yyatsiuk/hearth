"""Measure the input cost of an idle tool list, or recount the published measurements."""

import argparse
import csv
import subprocess
import sys
import tempfile
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from evals.neutral.arms import HEARTH_SETS, Runtime, add_runtime_options, configs
from evals.neutral.model import input_tokens, model_turn
from evals.neutral.sample import KIT

SYSTEM = "Reply with the single word OK. Call no tool."


def recorded(path: Path) -> None:
    with path.open(encoding="utf-8", newline="") as stream:
        totals = {
            (r["session"], r["tool_list"]): int(r["input_tokens"]) for r in csv.DictReader(stream)
        }
    base = totals["morning", "none"]
    print(
        f"Measured no-server input tokens: morning {base}, afternoon {totals['afternoon', 'none']}"
    )
    print("| Tool list | Tokens on morning basis | List share |")
    for name in (*HEARTH_SETS, "tavily"):
        session = "morning" if ("morning", name) in totals else "afternoon"
        share = totals[session, name] - totals[session, "none"]
        print(f"| {name} | {base + share:,} | {share:,} |")


def live(runtime: Runtime, sets: list[str], home: Path) -> None:
    arms = ["none", *[s if s in {"tavily", "hearth"} else "hearth_" + s for s in sets]]
    missing = {k for a in arms for k, ok in runtime.requirements(a).items() if not ok}
    if missing:
        raise ValueError("missing prerequisites: " + ", ".join(sorted(missing)))
    with configs(runtime, arms, home) as paths:
        base = 0
        for arm in arms:
            turn = model_turn(runtime, arm, paths[arm], SYSTEM, "Say OK.", 1, 300)
            server = None if arm == "none" else ("tavily" if arm == "tavily" else "hearth")
            if not turn.has_list(server):
                raise ValueError(f"{arm}: Claude Code did not confirm the requested tool list")
            result = turn.result
            tokens = input_tokens(result)
            if turn.calls or result.get("is_error") or result.get("num_turns") != 1 or not tokens:
                raise ValueError(
                    f"{arm}: expected a successful single turn with usage and no tool calls"
                )
            if arm == "none":
                base = tokens
            print(f"{arm}: {tokens} input tokens ({tokens - base} for the tool list)", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--recorded", action="store_true", help="offline, no model or servers")
    parser.add_argument(
        "--measurements",
        type=Path,
        default=KIT / "results/tool_list.csv",
        help="raw totals for --recorded",
    )
    parser.add_argument(
        "--sets",
        nargs="+",
        choices=[*HEARTH_SETS, "tavily"],
        default=list(HEARTH_SETS),
        help="live: one no-server turn, then one turn per set (Tavily needs a key)",
    )
    add_runtime_options(parser)
    args = parser.parse_args()
    try:
        if args.recorded:
            recorded(args.measurements)
        else:
            with tempfile.TemporaryDirectory(prefix="neutral-list-") as tmp:
                live(
                    Runtime.from_args(args),
                    ["hearth" if s == "all" else s for s in args.sets],
                    Path(tmp),
                )
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        parser.exit(1, f"measurement failed: {exc}\n")


if __name__ == "__main__":
    main()
