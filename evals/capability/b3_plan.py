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


_ROWS = frozenset({"R1", "R2", "R3", "R4", "R5", "R6", "R7", "R8", "T1", "W1", "W2", "W3"})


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
    if number not in (1, 3):
        raise ValueError("unknown pass")
    if task.row not in _ROWS:
        raise ValueError(f"unknown row {task.row}")
    if number == 3:
        # PROTOCOL-3, "Playwright in its own browser on W (2026-12-14)", a post-results
        # amendment by the owner: pass 1 attached Playwright to the shared Chrome profile on
        # W (cc_playwright_ext); pass 3 runs its default launch there once, reported apart.
        return ["cc_playwright"] if task.row.startswith("W") else []
    # Every reader arm runs on every task since 2026-12-14 (PROTOCOL-3, "Reader arms on all
    # 360"). Before it, cc_hearth_public ran on W1 and W2 only, and wigolo, Playwright and
    # Crawl4AI on the first 15 of each R and T row, 30 of W1, 15 of W2 and 10 of W3 (190).
    # The Playwright arm keeps its launch per row: its own browser on R and T, the
    # --extension attach (cc_playwright_ext) on W.
    browser = "cc_playwright_ext" if task.row.startswith("W") else "cc_playwright"
    arms = ["cc_default", "cc_hearth3", "cc_hearth_added", "cc_hearth_public"]
    arms.extend(["cc_wigolo", browser, "cc_crawl4ai"])
    if task.index <= 10:
        arms.extend(["gk_default", "gk_hearth"])
    if task.index <= 4:
        arms.extend(["cx_default", "cx_hearth3"])
    if task.row.startswith("W"):
        arms = _alternate(arms, task.draw)
    # cc_hearth_installed follows every older arm (PROTOCOL-3, 2026-12-14), so cutting it
    # never moves another arm. The Tavily and PageSift readers (PROTOCOL-3, 2026-12-14) run
    # on all 360 after it, so neither one reorders any arm scheduled before them.
    return [*arms, "cc_hearth_installed", "cc_tavily", "cc_pagesift"]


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
