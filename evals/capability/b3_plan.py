"""Which benchmark 3 arms run on a task, in draw order."""

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class BenchTask:
    id: str
    row: str
    question: str
    draw: int
    index: int
    url: str = ""


_OPEN = frozenset({"R1", "R2", "R3", "R4", "R5", "R6", "R7", "R8", "T1"})


def _limit(row: str) -> int:
    if row in _OPEN:
        return 15
    if row == "W1":
        return 30
    if row == "W2":
        return 15
    if row == "W3":
        return 10
    raise ValueError(f"unknown row {row}")


def _alternate(arms: list[str], draw: int) -> list[str]:
    """Even draw position: hearth first. Odd: the Playwright extension first."""
    if draw % 2 == 0 or "cc_playwright_ext" not in arms or "cc_hearth3" not in arms:
        return arms
    ordered = list(arms)
    hearth, browser = ordered.index("cc_hearth3"), ordered.index("cc_playwright_ext")
    ordered[hearth], ordered[browser] = ordered[browser], ordered[hearth]
    return ordered


def arms_for(task: BenchTask, number: int) -> list[str]:
    if number == 2:
        return ["cc_default", "cc_hearth3"] if task.index <= 10 else []
    if number != 1:
        raise ValueError("unknown pass")
    arms = ["cc_default", "cc_hearth3", "cc_hearth_added"]
    if task.row in {"W1", "W2"}:
        arms.append("cc_hearth_public")
    if task.index <= _limit(task.row):
        browser = "cc_playwright_ext" if task.row.startswith("W") else "cc_playwright"
        arms.extend(["cc_wigolo", browser, "cc_crawl4ai"])
    if task.index <= 10:
        arms.extend(["gk_default", "gk_hearth"])
    if task.index <= 4:
        arms.extend(["cx_default", "cx_hearth3"])
    if task.row.startswith("W"):
        return _alternate(arms, task.draw)
    return arms


def number_tasks(rows: list[tuple[str, str, str]]) -> list[BenchTask]:
    """rows are (id, row, question) in draw order. index is 1-based within the row.

    An id of the form ROW-NN keeps NN as its index, so a row drawn by several parts in slices
    (T1, 2026-12-13) gives each task the arms of its slot whatever order the slices finish in.
    Every task file drawn before that numbers the same either way: its ids run 1, 2, 3, ...
    """
    seen: dict[str, int] = {}
    tasks: list[BenchTask] = []
    for draw, (task_id, row, question) in enumerate(rows, start=1):
        seen[row] = seen.get(row, 0) + 1
        ordinal = re.fullmatch(re.escape(row) + r"-(\d+)", task_id)
        index = int(ordinal.group(1)) if ordinal else seen[row]
        tasks.append(BenchTask(task_id, row, question, draw, index))
    return tasks


def plan(tasks: list[BenchTask], number: int) -> list[tuple[BenchTask, str]]:
    picks: list[tuple[BenchTask, str]] = []
    for task in tasks:
        picks.extend((task, arm) for arm in arms_for(task, number))
    return picks
