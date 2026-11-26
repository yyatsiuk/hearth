"""A week of opening hours, kept whole when a question names hours, a day, open or closed.

An hours list is a run of short lines that name days and give times ("Monday" over
"8:00AM - 8:00PM", "Saturday 9:00 am - 5:00 pm", "Closed All Day") or a table whose rows
start with days. Its lines rarely hold a word of the question, so passage ranking kept
one of them or none: victorymed.com's hours came back as "[… 19 words skipped …]" for
"hours Sunday", and sjpl.org's regular hours were left out beside a holiday line
(2026-11-26).
"""

import re
from collections.abc import Iterator, Sequence

from hearth.passage_blocks import Block, assemble, is_list_item

_ASKS = re.compile(
    r"\b(?:hours?|open(?:s|ing)?|clos(?:e|es|ed|ing)|schedules?|today|tonight|tomorrow|"
    r"weekends?|weekdays?|holidays?|(?:mon|tues?|wednes|thurs?|fri|satur|sun)(?:day)?s?|"
    r"wed|thu)\b",
    re.I,
)
_DAY = re.compile(
    r"\b(?:(?:mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)(?:day)?s?|"
    r"(?:wednes|satur)days?|weekdays?|weekends?|daily|holidays?|every ?day)\b",
    re.I,
)
_DAY_RANGE = re.compile(
    rf"{_DAY.pattern}\s*(?:-|\u2013|\u2014|to|through|thru)\s*{_DAY.pattern}", re.I
)
_TIME = re.compile(
    r"\b\d{1,2}(?::\d{2})?\s*(?:am|pm|a\.m\.|p\.m\.)|\b\d{1,2}:\d{2}\b|\bnoon\b|\bmidnight\b|"
    r"\bclosed\b|\b24 hours\b|\bopen 24\b",
    re.I,
)
_LABEL = re.compile(r"\b(?:hours?|open(?:ing)?|schedule|times?)\b", re.I)
_LINE_CHARS = 120
_LABEL_CHARS = 60
_MAX_LIST = 1500
# Pinned hours never take more than this share of a reply.
_SHARE = 0.6


def asks_hours(query: str) -> bool:
    return bool(_ASKS.search(query))


def _shown(block: Block) -> str:
    text = block.text.strip()
    return text[2:] if is_list_item(text) else text


def _days(text: str) -> int:
    """Days a line names; a range ("Monday - Friday") names at least two."""
    return len(_DAY.findall(text)) + len(_DAY_RANGE.findall(text))


def _hours_line(block: Block) -> bool:
    text = _shown(block)
    if block.kind != "prose" or len(text) > _LINE_CHARS or text.count("\n") > 2:
        return False
    # A sentence ("We are closed on Sunday for cleaning.") is not a line of a schedule.
    if text.endswith(".") and len(text.split()) > 6:
        return False
    return bool(_DAY.search(text) or _TIME.search(text))


def _hours_table(block: Block) -> bool:
    rows = [line for line in block.text.splitlines() if line.startswith("|")]
    firsts = [row.strip("|").split("|", 1)[0] for row in rows]
    return block.kind == "table" and sum(bool(_DAY.search(cell)) for cell in firsts) >= 2


def _runs(page: Sequence[Block]) -> Iterator[tuple[int, ...]]:
    i = 0
    while i < len(page):
        if _hours_table(page[i]):
            yield (i,)
            i += 1
            continue
        j = i
        while j < len(page) and page[j].path == page[i].path and _hours_line(page[j]):
            j += 1
        run = page[i:j]
        text = "\n".join(b.text for b in run)
        if sum(_days(b.text) for b in run) >= 2 and _TIME.search(text) and len(text) <= _MAX_LIST:
            yield tuple(range(i, j))
        i = max(j, i + 1)


def _labelled(page: Sequence[Block], run: tuple[int, ...]) -> tuple[int, ...]:
    first = run[0]
    label = page[first - 1] if first else None
    if (
        label
        and label.kind == "prose"
        and label.path == page[first].path
        and len(label.text) <= _LABEL_CHARS
        and _LABEL.search(label.text)
    ):
        return (first - 1, *run)
    return run


def hours_lists(page: Sequence[Block], query: str, limit: int) -> tuple[tuple[int, ...], ...]:
    """Every hours list or table on the page, with its label, in page order, while they fit."""
    if not asks_hours(query):
        return ()
    room = int(limit * _SHARE)
    chosen: list[tuple[int, ...]] = []
    for run in _runs(page):
        group = _labelled(page, run)
        trial = sorted({i for g in (*chosen, group) for i in g})
        if len(assemble([page[i] for i in trial])[0]) <= room:
            chosen.append(group)
    return tuple(chosen)


def with_hours(
    page: Sequence[Block], focused: tuple[Block, ...], query: str, limit: int
) -> tuple[Block, ...]:
    """A focused answer (a holiday line, a table row) with the page's hours lists beside it."""
    for group in hours_lists(page, query, limit):
        # By position: a day name inside a selected holiday line is not the hours list.
        missing = [
            page[i]
            for i in group
            if not any(b.start <= page[i].start < b.start + len(b.text) for b in focused)
        ]
        trial = tuple(sorted((*focused, *missing), key=lambda b: b.start))
        if missing and len(assemble(trial)[0]) <= limit:
            focused = trial
    return focused
