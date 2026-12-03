"""Keep a list with a selected line that explicitly introduces it."""

import re
from bisect import bisect_right
from collections.abc import Iterator, Sequence
from dataclasses import replace

from hearth.answers.passages.blocks import Block, Heading, is_list_item, prefix, table_rows
from hearth.answers.passages.budget import Budget
from hearth.answers.passages.history import History, previously_shown

_COUNT = re.compile(r"\b(\d{1,6})\s+of\s+\d+\b", re.I)
_FOLLOWING = re.compile(r"\bthe following\b", re.I)
_STAMP = re.compile(r"^(?:last\s+)?updated\b[^\n]{0,60}\d", re.I)


def _bullets(page: Sequence[Block], first: int, remaining: int | None) -> Iterator[int]:
    block = page[first]
    indentation = len(block.text) - len(block.text.lstrip())
    for j in range(first, len(page)):
        part = page[j]
        if part.path != block.path or part.kind != "prose":
            break
        if is_list_item(part.text) and len(part.text) - len(part.text.lstrip()) == indentation:
            if remaining == 0:
                break
            if remaining is not None:
                remaining -= 1
        elif not (part.text.startswith(("  ", "\t")) or part.source_word):
            break
        yield j


def _rows(page: Sequence[Block], first: int, remaining: int | None) -> Iterator[int]:
    path = page[first].path
    for j in range(first, len(page)):
        row = page[j]
        if (
            row.kind != "table"
            or row.path != path
            or (remaining is not None and j - first >= remaining)
        ):
            break
        yield j
        if not path or not path[-1].table:
            break  # An unsplit table is one complete object.


def _outline(path: Sequence[Heading]) -> tuple[Heading, ...]:
    return tuple(h for h in path if not h.table and not h.caption)


def announced(page: Sequence[Block], i: int) -> Iterator[int]:
    """Source positions belonging to a single independently matching introduction."""
    intro = page[i]
    line = intro.text.strip("*_ ")
    if intro.kind != "prose" or "\n" in line or is_list_item(intro.text):
        return
    count = _COUNT.search(line)
    if not (count or line.endswith(":") or _FOLLOWING.search(line)):
        return
    first = i + 1
    if first < len(page) and page[first].path == intro.path and _STAMP.match(page[first].text):
        first += 1
    remaining = int(count[1]) if count else None
    if first == len(page) or remaining == 0:
        return
    block = page[first]
    if block.path == intro.path and is_list_item(block.text):
        group = _bullets(page, first, remaining)
    elif block.kind == "table" and _outline(block.path) == intro.path:
        group = _rows(page, first, remaining)
    else:
        return
    yield from range(i + 1, first)  # The update time between the count and its items.
    yield from group


def first_item(page: Sequence[Block], intro: int) -> tuple[int, ...]:
    """Count a timestamp towards the cost of quoting the first item below it."""
    for j in announced(page, intro):
        if is_list_item(page[j].text) or page[j].kind == "table":
            return tuple(range(intro, j + 1))
    return ()


def add_prefix(budget: Budget, indices: tuple[int, ...]) -> bool:
    """When the whole announced table will not fit, pack its rows at the remaining budget."""
    if budget.add(*indices):
        return True
    i = indices[-1]
    block = budget.page[i]
    if block.kind != "table" or (block.path and block.path[-1].table) or i in budget.chosen:
        return False
    rows = list(table_rows(block))
    if not rows:
        return False
    original = budget.page

    # Try one real row to measure the heading, introduction, and both adjoining skip markers.
    def cut(n: int) -> Block:
        last = rows[n - 1]
        end = last.start + len(last.text) - block.start
        return replace(
            block, text=block.text[:end], words=last.word_start + last.words - block.word_start
        )

    first = cut(1)

    def substitute(b: Block) -> tuple[Block, ...]:
        return (*original[:i], b, *original[i + 1 :])

    budget.page = substitute(first)
    if not budget.add(*indices):
        budget.page = original
        return False
    pos = bisect_right(budget.chosen, i)
    after = original[budget.chosen[pos]] if pos < len(budget.chosen) else None
    gap = len(prefix(first, after)) if after else 0
    best = first
    delta = 0
    for n in range(2, len(rows) + 1):
        trial = cut(n)
        cost = len(trial.text) - len(first.text) + (len(prefix(trial, after)) - gap if after else 0)
        if cost > budget.remaining:
            break
        best, delta = trial, cost
    budget.page = substitute(best)
    budget.remaining -= delta
    return True


def tail_marker(end: int, pieces: Sequence[Block]) -> str:
    if not pieces:
        return ""
    last = pieces[-1]
    gap = end - (last.source_end_word or last.word_start + last.words)
    return f"\n\n[… {gap:,} words skipped …]" if gap > 0 else ""


def list_quote(
    page: Sequence[Block], intro: int, shown: tuple[Block, ...], room: int, seen: History
) -> tuple[tuple[Block, ...], int]:
    """Add the longest fitting prefix, charging its exact separators and a trailing skip."""
    extras: list[Block] = []
    left = room
    end = 0
    for j in announced(page, intro):
        b = page[j]
        end = b.word_start + b.words
        left -= len(b.text)
        if left >= 0 or b.kind == "table":
            extras.append(b)
    if not end:
        return shown, 0
    parts, copies = previously_shown(tuple(extras), seen)
    existing = set(shown)
    fresh = (b for j, b in enumerate(parts) if j not in copies and b not in existing)
    pool = tuple(sorted((*shown, *fresh), key=lambda b: b.start))

    def fit(limit: int) -> tuple[tuple[Block, ...], int]:
        budget = Budget(pool, limit)
        if not budget.add(*(j for j, b in enumerate(pool) if b in existing)):
            return shown, 0
        for j, part in enumerate(pool):
            if part not in existing and not add_prefix(budget, (j,)):
                break
        return tuple(budget.page[j] for j in budget.chosen), budget.remaining

    pieces, spare = fit(room)
    if len(tail_marker(end, pieces)) > spare:
        pieces, _ = fit(room - len(tail_marker(end, shown)))
    return pieces, end
