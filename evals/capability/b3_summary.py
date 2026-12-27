"""Count benchmark 3's final grades into a JSON summary that holds no question, answer or page text.

    uv run python -m evals.capability.b3_summary   # writes evals/capability/b3-summary.json

An arm is measured only when it has a valid final grade for every one of the 360 first-pass tasks
and no `notes/<arm>-invalid` flag. Every other arm is listed as not measured yet, with no numbers.
"""

import argparse
import json
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, replace
from math import sqrt
from pathlib import Path
from statistics import fmean, median
from typing import Any

from evals.capability.b3_context import context_tokens, transcript_path
from evals.capability.design_b3 import B3
from evals.neutral.analyze import sign_test

ROOT = Path.home() / ".hearth-bench" / "capability" / "b3"
OUT = Path(__file__).resolve().parent / "b3-summary.json"
OUTCOMES = ("CORRECT", "WRONG", "NO ANSWER")
ROW_TASKS = {row: len(slots) for row, slots in B3.items()}
TASKS = sum(ROW_TASKS.values())
BASELINE = "cc_default"
HEARTH_ONLY = "cc_hearth3"
# Playwright ran its own browser on R and T rows and the extension on W rows: one arm.
MERGED = {"cc_playwright_ext": "cc_playwright"}
CLAUDE_ARMS = (
    "cc_default",
    "cc_hearth_added",
    "cc_hearth_installed",
    "cc_hearth_public",
    "cc_hearth3",
    "cc_playwright",
    "cc_wigolo",
    "cc_crawl4ai",
    "cc_tavily",
    "cc_pagesift",
)
STEALTH_ARM = "cc_crawl4ai"
PLAYWRIGHT, HEARTH_PUBLIC = "cc_playwright", "cc_hearth_public"
# Pass 1 on R and T with pass 3 on W: Playwright at its default on every question.
DEFAULT_PLAYWRIGHT = "cc_playwright_default"
# PROTOCOL-3, "Playwright in its own browser on W (2026-12-14)": pass 3 ran and was graded in
# folders of its own (lanes/batch3-<row>, grades3/<row>) beside the main ones.
FOLDERS = (("grades", "batch"), ("grades3", "batch3"))
OWN_BROWSER_ROWS = ("W1", "W2", "W3")
DENIAL_PAIRS = ("cc_hearth3", "cc_hearth_added")
OTHER_HARNESSES = {"grok": ("gk_default", "gk_hearth"), "codex": ("cx_default", "cx_hearth3")}
GROUPS = {
    "files": ("R1", "R2", "R3", "R4", "R5", "R6", "R7", "R8", "T1"),
    "refused": ("W1", "W2"),
    "control": ("W3",),
}
METRICS = ("cost_usd", "seconds", "total_tokens")
Z95 = 1.959963984540054


@dataclass(frozen=True)
class Grade:
    id: str
    row: str
    arm: str
    run_pass: int
    outcome: str
    cost_usd: float | None
    seconds: float | None
    total_tokens: float | None
    hearth_called: bool
    # The agent turned on Crawl4AI's per-call stealth option in this run (PROTOCOL-3 rule 9).
    stealth: bool = False
    # Input tokens of the last main-model request: the context held when it answered.
    context_tokens: float | None = None

    @property
    def correct(self) -> bool:
        return self.outcome == "CORRECT"


def _number(value: object) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def _jsonl(path: Path) -> Iterator[dict[str, Any]]:
    with path.open(encoding="utf-8") as lines:
        for line in lines:
            if line.strip():
                yield json.loads(line)


def grade(record: dict[str, Any]) -> Grade | None:
    """Keep only the counted fields of a valid final grade; drop every text field at once."""
    if record.get("valid") is not True or record.get("outcome") not in OUTCOMES:
        return None
    calls = record.get("calls") or []
    arm = str(record["arm"])
    return Grade(
        id=str(record["id"]),
        row=str(record["row"]),
        arm=MERGED.get(arm, arm),
        run_pass=int(record["pass"]),
        outcome=str(record["outcome"]),
        cost_usd=_number(record.get("cost_usd")),
        seconds=_number(record.get("seconds")),
        total_tokens=_number(record.get("total_tokens")),
        hearth_called=any(str(c.get("tool", "")).startswith("mcp__hearth__") for c in calls),
    )


type RunKey = tuple[str, str, int, object, object]


def _run_key(record: dict[str, Any]) -> RunKey:
    """(id, runner arm, pass, seconds, cost_usd): what ties a final grade to its run."""
    return (
        str(record.get("id")),
        str(record.get("arm")),
        int(record.get("pass") or 0),
        record.get("seconds"),
        record.get("cost_usd"),
    )


def live_runs(root: Path) -> dict[RunKey, bool]:
    """Runs still in runs.jsonl, each with its `crawl4ai_stealth` flag.

    A quarantined run has moved to runs.quarantined.jsonl and is absent here.
    """
    keys: dict[RunKey, bool] = {}
    for _, batch in FOLDERS:
        for row in ROW_TASKS:
            path = root / "lanes" / f"{batch}-{row}" / "runs.jsonl"
            if path.exists():
                for run in _jsonl(path):
                    keys[_run_key(run)] = run.get("crawl4ai_stealth") is True
    return keys


def load_grades(root: Path) -> list[Grade]:
    """Valid final grades whose run is still in runs.jsonl with the same seconds and cost.

    A grade left behind by a quarantined run (re-run since, or not yet) is not counted, the
    same rule the recheck and the splice step use.
    """
    runs = live_runs(root)
    grades: list[Grade] = []
    seen: set[tuple[str, str, int]] = set()
    for (folder, batch), row in ((f, r) for f in FOLDERS for r in ROW_TASKS):
        path = root / folder / row / "final.jsonl"
        if not path.exists():
            continue
        for record in _jsonl(path):
            kept = grade(record)
            run = _run_key(record)
            if kept is None or run not in runs:
                continue
            context = context_tokens(transcript_path(root, record, batch))
            kept = replace(kept, stealth=runs[run], context_tokens=context)
            key = (kept.id, kept.arm, kept.run_pass)
            if key in seen:
                raise ValueError(f"two final grades for {key}")
            seen.add(key)
            grades.append(kept)
    return grades


def load_denials(root: Path, arm: str = BASELINE, run_pass: int = 1) -> dict[str, Counter[str]]:
    """Permission-check refusals per task for one arm's valid runs, by tool name."""
    denials: dict[str, Counter[str]] = {}
    for row in ROW_TASKS:
        path = root / "lanes" / f"batch-{row}" / "runs.jsonl"
        if not path.exists():
            continue
        for run in _jsonl(path):
            if run.get("arm") != arm or run.get("pass") != run_pass or run.get("valid") is not True:
                continue
            refused = Counter(
                str(d.get("tool_name") or d.get("tool") or "unknown")
                for d in run.get("permission_denials") or []
                if isinstance(d, dict)
            )
            if refused:
                denials[str(run["id"])] = refused
    return denials


def wilson(correct: int, total: int, z: float = Z95) -> tuple[float, float]:
    if total <= 0:
        raise ValueError("an interval needs at least one graded task")
    share = correct / total
    centre = share + z * z / (2 * total)
    spread = z * sqrt(share * (1 - share) / total + z * z / (4 * total * total))
    scale = 1 + z * z / total
    # Full precision: the docs round once, when they render (see b3_words).
    return (centre - spread) / scale, (centre + spread) / scale


def by_task(grades: Iterable[Grade], arm: str, run_pass: int = 1) -> dict[str, Grade]:
    return {g.id: g for g in grades if g.arm == arm and g.run_pass == run_pass}


def qualifies(tasks: dict[str, Grade], flagged: bool) -> bool:
    if flagged:
        return False
    rows = Counter(g.row for g in tasks.values())
    return rows == Counter(ROW_TASKS)


def tally(tasks: Iterable[Grade]) -> dict[str, Any]:
    graded = list(tasks)
    outcomes = Counter(g.outcome for g in graded)
    correct = outcomes["CORRECT"]
    return {
        "graded": len(graded),
        "correct": correct,
        "wrong": outcomes["WRONG"],
        "no_answer": outcomes["NO ANSWER"],
        "wilson95": wilson(correct, len(graded)) if graded else None,
    }


def paired(
    left: dict[str, Grade], right: dict[str, Grade], keep: Callable[[str], bool] = lambda _: True
) -> dict[str, Any]:
    """Counts on the tasks both arms have, `left_only` meaning only the left arm was correct.

    `right_when_left_only` holds the right arm's outcomes on the tasks only the left got right.
    """
    tasks = [t for t in sorted(left.keys() & right.keys()) if keep(t)]
    cells: Counter[tuple[bool, bool]] = Counter((left[t].correct, right[t].correct) for t in tasks)
    left_only, right_only = cells[True, False], cells[False, True]
    missed = Counter(right[t].outcome for t in tasks if left[t].correct and not right[t].correct)
    return {
        "n": sum(cells.values()),
        "left_correct": cells[True, True] + left_only,
        "right_correct": cells[True, True] + right_only,
        "both": cells[True, True],
        "left_only": left_only,
        "right_only": right_only,
        "neither": cells[False, False],
        "p": sign_test(left_only, right_only),
        "right_when_left_only": {o: missed[o] for o in OUTCOMES[1:]},
    }


def matched_medians(left: dict[str, Grade], right: dict[str, Grade]) -> dict[str, Any]:
    """Median cost, seconds and tokens on the tasks both arms got right."""
    both = sorted(t for t in left.keys() & right.keys() if left[t].correct and right[t].correct)
    result: dict[str, Any] = {"both_correct": len(both)}
    for metric in METRICS:
        pairs = [
            (getattr(left[t], metric), getattr(right[t], metric))
            for t in both
            if getattr(left[t], metric) is not None and getattr(right[t], metric) is not None
        ]
        result[metric] = {
            "matched": len(pairs),
            "left": median(a for a, _ in pairs) if pairs else None,
            "right": median(b for _, b in pairs) if pairs else None,
        }
    return result


def comparison(left_arm: str, right_arm: str, arms: dict[str, dict[str, Grade]]) -> dict[str, Any]:
    left, right = arms[left_arm], arms[right_arm]
    result = {"left": left_arm, "right": right_arm, **paired(left, right)}
    result["groups"] = {
        name: paired(left, right, lambda t, rows=rows: left[t].row in rows)  # type: ignore[misc]
        for name, rows in GROUPS.items()
    }
    result["rows"] = {
        row: paired(left, right, lambda t, row=row: left[t].row == row)  # type: ignore[misc]
        for row in ROW_TASKS
    }
    result["medians"] = matched_medians(left, right)
    return result


def row_medians(tasks: dict[str, Grade]) -> dict[str, dict[str, Any]]:
    """Median cost and seconds per question in each row, over the runs that logged each value."""
    result: dict[str, dict[str, Any]] = {}
    for row in ROW_TASKS:
        in_row = [g for g in tasks.values() if g.row == row]
        costs = [g.cost_usd for g in in_row if g.cost_usd is not None]
        times = [g.seconds for g in in_row if g.seconds is not None]
        result[row] = {
            "cost_usd": median(costs) if costs else None,
            "seconds": median(times) if times else None,
            "runs_with_cost": len(costs),
        }
    return result


PER_QUESTION = ("seconds", "context_tokens", "cost_usd", "total_tokens")


def per_question(tasks: dict[str, Grade]) -> dict[str, Any]:
    """Time, context, cost and tokens per question over every pass-1 run of one setup.

    Unlike the paired medians, these cover all questions, right or wrong. Cost is also given as
    a mean and a total, so expensive questions count. A run with no record of a value (a run
    that hit the time limit carries no tokens or cost) is left out of that value only, and
    counted.
    """
    result: dict[str, Any] = {"runs": len(tasks)}
    for metric in PER_QUESTION:
        values = [v for g in tasks.values() if (v := getattr(g, metric)) is not None]
        result[metric] = median(values) if values else None
        result[f"{metric}_missing"] = len(tasks) - len(values)
    costs = [g.cost_usd for g in tasks.values() if g.cost_usd is not None]
    result["cost_usd_mean"] = fmean(costs) if costs else None
    result["cost_usd_total"] = sum(costs)
    return result


def _stealth(tasks: dict[str, Grade]) -> dict[str, Any]:
    """Rule 9: Crawl4AI's result with and without the runs where the agent turned on stealth."""
    plain = [g for g in tasks.values() if not g.stealth]
    return {"flagged": len(tasks) - len(plain), "without_flagged": tally(plain)}


def summarise(
    grades: list[Grade], denials: dict[str, Counter[str]], flags: set[str]
) -> dict[str, Any]:
    arms: dict[str, dict[str, Grade]] = {}
    listing: dict[str, Any] = {}
    for arm in CLAUDE_ARMS:
        tasks = by_task(grades, arm)
        flagged = arm in flags or any(MERGED.get(f) == arm for f in flags)
        if not qualifies(tasks, flagged):
            listing[arm] = {"status": "not measured yet"}
            continue
        arms[arm] = tasks
        rows = {row: tally(g for g in tasks.values() if g.row == row) for row in ROW_TASKS}
        groups = {
            name: tally(g for g in tasks.values() if g.row in members)
            for name, members in GROUPS.items()
        }
        listing[arm] = {"status": "measured", **tally(tasks.values()), "groups": groups}
        listing[arm]["rows"] = rows
        listing[arm]["per_question"] = per_question(tasks)
        listing[arm]["row_medians"] = row_medians(tasks)
        if arm == STEALTH_ARM:
            listing[arm]["stealth"] = _stealth(tasks)
    summary: dict[str, Any] = {"tasks": TASKS, "rows": ROW_TASKS, "groups": GROUPS}
    summary["arms"] = listing
    summary["other_harnesses"] = _other(grades, flags)
    summary["playwright_own_browser"] = own_browser(grades, arms)
    if BASELINE not in arms:
        return summary
    measured = [a for a in arms if a != BASELINE]
    summary["against_claude_code_alone"] = [comparison(a, BASELINE, arms) for a in measured]
    if HEARTH_ONLY in arms:
        summary["against_hearth_only"] = [
            comparison(HEARTH_ONLY, a, arms) for a in measured if a != HEARTH_ONLY
        ]
    if HEARTH_PUBLIC in arms:
        measured_own = summary["playwright_own_browser"]["status"] == "measured"
        summary["against_hearth_public"] = _against_public(grades, arms, measured_own)
    summary["permission_denials"] = _denials(denials, arms)
    summary["repeat"] = _repeat(grades, arms)
    if "cc_hearth_added" in arms:
        runs = arms["cc_hearth_added"].values()
        summary["hearth_called"] = {
            "cc_hearth_added": {"runs": len(runs), "called": sum(g.hearth_called for g in runs)}
        }
    return summary


def _grouped(left: dict[str, Grade], right: dict[str, Grade]) -> dict[str, Any]:
    """`paired` on the tasks both have, and in each question group among them."""
    shared = left.keys() & right.keys()
    groups = {
        name: paired(left, right, lambda t, rows=rows: left[t].row in rows)  # type: ignore[misc]
        for name, rows in GROUPS.items()
        if any(left[t].row in rows for t in shared)
    }
    return {**paired(left, right), "groups": groups}


def own_browser(grades: list[Grade], arms: dict[str, dict[str, Grade]]) -> dict[str, Any]:
    """PROTOCOL-3 pass 3: Playwright MCP at its default launch (its own browser) on the W rows.

    Pass 1 attached it to the shared Chrome profile there. `shipped` is Playwright in its own
    browser on every question: pass 1 on the other rows, pass 3 on W. Reported beside pass 1.
    """
    own = by_task(grades, PLAYWRIGHT, 3)
    expected = Counter({row: ROW_TASKS[row] for row in OWN_BROWSER_ROWS})
    complete = Counter(g.row for g in own.values()) == expected
    if not complete or any(a not in arms for a in (PLAYWRIGHT, HEARTH_ONLY, HEARTH_PUBLIC)):
        return {"status": "not measured yet", "graded": len(own)}
    attached = {t: g for t, g in arms[PLAYWRIGHT].items() if t in own}
    shipped = arms[PLAYWRIGHT] | own
    result: dict[str, Any] = {"status": "measured", **tally(own.values())}
    result["per_question"] = per_question(own)
    result["attached"] = {**tally(attached.values()), "per_question": per_question(attached)}
    result["against_attached"] = _grouped(own, attached)
    result["shipped"] = {
        **tally(shipped.values()),
        "per_question": per_question(shipped),
        "row_medians": row_medians(shipped),
    }
    for key, arm in (("hearth_only", HEARTH_ONLY), ("hearth_public", HEARTH_PUBLIC)):
        result[f"against_{key}"] = {
            "w": _grouped(arms[arm], own),
            "all": _grouped(arms[arm], shipped),
        }
    return result


def _against_public(
    grades: list[Grade], arms: dict[str, dict[str, Grade]], own_measured: bool
) -> list[dict[str, Any]]:
    """hearth with its default settings against every other one-tool setup, as the README shows.

    Playwright's default (its own browser everywhere) joins once pass 3 covers the W rows.
    """
    shown = dict(arms)
    if own_measured:
        shown[DEFAULT_PLAYWRIGHT] = arms[PLAYWRIGHT] | by_task(grades, PLAYWRIGHT, 3)
    skip = {HEARTH_PUBLIC, BASELINE, "cc_hearth_added", "cc_hearth_installed"}
    return [comparison(HEARTH_PUBLIC, a, shown) for a in shown if a not in skip]


def _denials(denials: dict[str, Counter[str]], arms: dict[str, dict[str, Grade]]) -> dict[str, Any]:
    total: Counter[str] = Counter()
    for refused in denials.values():
        total.update(refused)
    result: dict[str, Any] = {"runs": len(denials), "by_tool": dict(sorted(total.items()))}
    result["without_those_runs"] = [
        {
            "left": arm,
            "right": BASELINE,
            **paired(arms[arm], arms[BASELINE], lambda t: t not in denials),
        }
        for arm in DENIAL_PAIRS
        if arm in arms
    ]
    return result


def _repeat(grades: list[Grade], arms: dict[str, dict[str, Grade]]) -> dict[str, Any] | None:
    if HEARTH_ONLY not in arms:
        return None
    later_left, later_right = by_task(grades, HEARTH_ONLY, 2), by_task(grades, BASELINE, 2)
    same = later_left.keys() & later_right.keys()
    if not same:
        return None
    first_left = {t: arms[HEARTH_ONLY][t] for t in same}
    first_right = {t: arms[BASELINE][t] for t in same}
    return {
        "left": HEARTH_ONLY,
        "right": BASELINE,
        "second_pass": paired(later_left, later_right),
        "first_pass_same_tasks": paired(first_left, first_right),
    }


def _other(grades: list[Grade], flags: set[str]) -> dict[str, Any]:
    """Other harnesses keep their own denominators; under 360 questions they are partial."""
    result: dict[str, Any] = {}
    for name, (default, hearth) in OTHER_HARNESSES.items():
        left, right = by_task(grades, hearth), by_task(grades, default)
        if flags & {default, hearth} or not left.keys() & right.keys():
            result[name] = {"status": "not measured yet"}
            continue
        pair = paired(left, right)
        status = "measured" if pair["n"] == TASKS else "partial"
        result[name] = {"status": status, "left": hearth, "right": default, **pair}
    return result


def flags(root: Path) -> set[str]:
    notes = root / "notes"
    if not notes.is_dir():
        return set()
    return {p.name.removesuffix("-invalid") for p in notes.glob("*-invalid")}


def rounded(value: Any) -> Any:
    """Eight significant digits: more than any table shows, and no long runs of stray digits."""
    if isinstance(value, float):
        return float(f"{value:.8g}")
    if isinstance(value, dict):
        return {key: rounded(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [rounded(item) for item in value]
    return value


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args()
    grades = load_grades(args.root)
    summary = summarise(grades, load_denials(args.root), flags(args.root))
    text = json.dumps(rounded(summary), indent=1, sort_keys=False)
    args.out.write_text(text + "\n", encoding="utf-8")
    measured = [a for a, v in summary["arms"].items() if v["status"] == "measured"]
    print(f"{len(grades)} valid final grades; measured: {', '.join(measured) or 'none'}")


if __name__ == "__main__":
    main()
