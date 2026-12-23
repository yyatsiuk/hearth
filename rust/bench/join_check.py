"""The whole page read against Python's, through hearth's own switch (engine/core.py). For the
join alone.

usage: join_check.py SET ... [--limit PAGES] [--show]        stored ordinary eval served made-up
                              corners
       join_check.py --held-back                             100 pages no builder has seen, nor
                              their differences

With HEARTH_RUST_TRIAL=1 the stages of parcels that have not landed are answered by Python, so
every page is read whole.

Each page is read by Python, then with the switch on. Says how many documents are the same, which
fields differ on how many pages, and why pages were left to Python. `--show` prints the first
differing lines, on open sets only.
"""

from __future__ import annotations

import argparse
import sys
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from itertools import islice
from pathlib import Path
from typing import Any

import by_python
import pages
import rustlib

from hearth.engine import core

pages.WHOLE = True
OPEN = {"made-up", "corners", "rules"}


def fields(document: Any) -> dict[str, Any]:
    held: dict[str, Any] = document.model_dump(mode="json")
    held["meta"] = list(held["meta"].items())  # their order is part of the reply
    held |= {f"stats.{k}": v for k, v in held.pop("stats").items()} | {
        f"diagnostics.{k}": v for k, v in held.pop("diagnostics").items()
    }
    return held


def first_difference(python: Any, rust: Any) -> str:
    if isinstance(python, str) and isinstance(rust, str):
        left, right = python.split("\n"), rust.split("\n")
        at = next(
            (i for i, (a, b) in enumerate(zip(left, right, strict=False)) if a != b),
            min(len(left), len(right)),
        )
        return f"line {at}\n      Python {left[at : at + 1]}\n      Rust   {right[at : at + 1]}"
    return f"\n      Python {str(python)[:300]}\n      Rust   {str(rust)[:300]}"


@dataclass
class Tally:
    counts: Counter[str] = field(default_factory=Counter)
    wrong: Counter[str] = field(default_factory=Counter)
    clock: dict[str, float] = field(default_factory=lambda: {"python": 0.0, "rust": 0.0})


def both(read: Callable[[], Any], library: Path, tally: Tally) -> dict[str, Any]:
    """The page read by Python, then with the switch on; None for a read that raised."""
    documents: dict[str, Any] = {}
    for mode in ("python", "rust"):
        if why := core.use(mode, library):  # type: ignore[arg-type]
            raise SystemExit(why)
        core.reset_counts()
        started = time.process_time()
        try:
            documents[mode] = read()
        except (ValueError, RecursionError) as problem:
            documents[mode] = None
            tally.counts[f"{mode} cannot read it: {type(problem).__name__}"] += 1
        tally.clock[mode] += time.process_time() - started
    return documents


def compare(name: str, documents: dict[str, Any], tally: Tally, show: bool) -> None:
    said = core.counts()
    if "read" not in said:
        tally.counts.update(said or {"not asked": 1})
        return
    python, rust = fields(documents["python"]), fields(documents["rust"])
    different = [k for k in python if python[k] != rust[k]]
    tally.wrong.update(different)
    tally.counts["different" if different else "identical"] += 1
    if different and show and tally.counts["different"] <= 5:
        print(name)
        for k in different:
            print(f"    {k}: {first_difference(python[k], rust[k])}")


def main() -> None:
    ask = argparse.ArgumentParser()
    ask.add_argument("sets", nargs="*")
    ask.add_argument("--limit", type=int, default=10_000)
    ask.add_argument("--held-back", action="store_true")
    ask.add_argument("--show", action="store_true")
    a = ask.parse_args()
    tally, library = Tally(), Path(rustlib.built())
    if rustlib.TRIAL:
        by_python.register(rustlib.call)
    chosen = [(name, pages.pages(name)) for name in a.sets]
    if a.held_back:
        chosen = [("held back", pages.held_back())]
    for which, found in chosen:
        for name, read in islice(found, a.limit):
            shown = a.show and which in OPEN
            compare(f"{which}/{name}", both(read, library, tally), tally, shown)
    for why, n in tally.counts.most_common():
        print(f"{n:6} {why}")
    if rustlib.TRIAL:
        asked = ", ".join(f"{k} ({n})" for k, n in by_python.asked.most_common())
        print("answered by Python:", asked or "nothing")
    print("fields that differ:", dict(tally.wrong.most_common()) or "none")
    spent = tally.clock
    print(f"CPU: Python {spent['python']:.2f} s, with the switch on {spent['rust']:.2f} s")
    sys.exit(1 if tally.counts["different"] or tally.counts[core.FAULT] else 0)


if __name__ == "__main__":
    main()
