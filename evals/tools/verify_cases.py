"""Check eval cases against the captured ground truth.

A needle must occur in the page's content lines (MAIN, BODY, PDF, TEXT). An anti-needle
must occur somewhere on the page but not in the content lines. Run this after writing or
editing cases:

    uv run python evals/tools/verify_cases.py [--cases evals/cases]

Exit code 1 when any case has a problem.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Any

import yaml

from hearth.config import paths
from hearth.evalkit.normalization import normalise, squash

__all__ = ["normalise", "squash"]

CONTENT_REGIONS = {"MAIN", "BODY", "PDF", "TEXT"}
EXPECT = {"ok", "blocked", "login_wall", "consent_wall", "not_found", "error", "unsupported"}
CATEGORIES = {
    "docs", "article", "forum", "code", "paper", "pdf", "text", "spa", "table", "math",
    "news", "i18n", "long", "protected", "wall", "error",
}  # fmt: skip


def load_groundtruth(case_id: str) -> tuple[str, str, str] | None:
    """Return the page's content text, its aside text and the rest of its chrome."""
    path = paths().evals / "groundtruth" / f"{case_id}.txt"
    if not path.exists():
        return None
    content: list[str] = []
    aside: list[str] = []
    rest: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        match = re.match(r"\[([A-Z]+)\|[^\]]*\] (.*)", line)
        if not match:
            continue
        region = match.group(1)
        target = content if region in CONTENT_REGIONS else aside if region == "ASIDE" else rest
        target.append(match.group(2))
    return normalise(" ".join(content)), normalise(" ".join(aside)), normalise(" ".join(rest))


# Any: a case is one YAML mapping; `needles` and `anti_needles` are read as lists below.
def check(case: dict[str, Any], seen: set[str]) -> list[str]:
    problems: list[str] = []
    case_id = str(case.get("id", ""))
    if not case_id or case_id in seen:
        problems.append("missing or duplicate id")
    seen.add(case_id)
    if case.get("category") not in CATEGORIES or not case_id.startswith(f"{case.get('category')}-"):
        problems.append("category missing, unknown, or not the id prefix")
    if case.get("expect") not in EXPECT:
        problems.append(f"expect must be one of {sorted(EXPECT)}")
    needles = [str(n) for n in case.get("needles") or []]
    antis = [str(n) for n in case.get("anti_needles") or []]
    if case.get("expect") == "ok" and len(needles) < 4:
        problems.append("an ok case needs at least 4 needles")
    truth = load_groundtruth(case_id)
    if truth is None:
        if needles or antis:
            problems.append("no ground truth captured")
        return problems
    content, aside, rest = truth
    # Some pages use <aside> for callouts, examples and quoted posts as well as sidebars.
    needle_text = f"{content} {aside}" if case.get("aside_is_content") else content
    for needle in needles:
        if len(needle.split()) < 3 and len(needle) < 12:
            problems.append(f"needle too short: {needle!r}")
        elif normalise(needle) not in needle_text:
            problems.append(f"needle not in page content: {needle!r}")
    for anti in antis:
        folded = normalise(anti)
        if folded in content:
            problems.append(f"anti-needle also occurs in content: {anti!r}")
        elif folded not in f"{aside} {rest}":
            problems.append(f"anti-needle not on the page: {anti!r}")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description="Check eval cases against ground truth.")
    parser.add_argument("--cases", type=Path, default=Path("evals/cases"))
    args = parser.parse_args()

    seen: set[str] = set()
    total = bad = 0
    for path in sorted(args.cases.glob("*.yaml")):
        for case in yaml.safe_load(path.read_text(encoding="utf-8")) or []:
            total += 1
            problems = check(case, seen)
            if problems:
                bad += 1
                print(f"{path.name}: {case.get('id')}")
                for problem in problems:
                    print(f"    {problem}")
    print(f"{total} cases, {bad} with problems")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
