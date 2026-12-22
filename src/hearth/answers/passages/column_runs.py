"""Column labels and their values written one per line are read back as a table.

A page can draw a table with one line per cell: the column labels, then each row's
values in the same order. broadway.com's "PERFORMANCE DATE / PERFORMANCE TIME / SECTION
/ LOW PRICE / HIGH PRICE" with two rows of prices below came back as four labels and a
date, and flightaware.com's "Date / Departure / Arrival / Aircraft / Duration" the same
way (2026-11-26). Rebuilt as a table, the rows answer by the existing table rules.
"""

import re
from collections.abc import Sequence
from dataclasses import replace

from hearth.answers.passages.blocks import Block
from hearth.reply_memo import per_reply_by_identity

_LABEL = re.compile(r"[A-Za-z][A-Za-z ()/&.'-]{0,30}")
_MIN_COLUMNS = 3
_MAX_COLUMNS = 8
_MAX_VALUE = 120
_LABEL_WORDS = 3


def _label(block: Block) -> bool:
    # A column label is a word or three ("LOW PRICE", "Departure"), not a diagram's
    # caption ("Before write (after fork)").
    text = block.text.strip()
    return (
        block.kind == "prose"
        and "\n" not in text
        and bool(_LABEL.fullmatch(text))
        and len(text.split()) <= _LABEL_WORDS
        and "(" not in text
    )


def _value(block: Block, path: tuple[object, ...]) -> bool:
    text = block.text.strip()
    return (
        block.kind == "prose"
        and block.path == path
        and bool(text)
        and len(text) <= _MAX_VALUE
        and "|" not in text
        and not text.startswith(("#", "- ", "* "))
    )


def _run(page: Sequence[Block], i: int) -> tuple[int, int, int] | None:
    """Where a drawn table starting near i begins, its columns and its rows."""
    path = page[i].path
    k = 0
    while i + k < len(page) and page[i + k].path == path and _label(page[i + k]):
        k += 1
    values = 0
    while i + k + values < len(page) and _value(page[i + k + values], path):
        values += 1
    for columns in range(min(k, _MAX_COLUMNS), _MIN_COLUMNS - 1, -1):
        # The values fill whole rows, and each row holds a number: values, not labels.
        if values < columns or values % columns:
            continue
        first = i + k
        groups = [
            page[first + r * columns : first + (r + 1) * columns] for r in range(values // columns)
        ]
        if all(any(re.search(r"\d", b.text) for b in group) for group in groups):
            # Label lines before the column labels ("Pricing by Section") stay as they are.
            return i + k - columns, columns, len(groups)
    return None


def _cell(text: str) -> str:
    return " ".join(text.replace("|", "\\|").split())


@per_reply_by_identity
def column_tables(page: tuple[Block, ...]) -> tuple[Block, ...]:
    """The page, with each drawn table of at least three columns made one table block."""
    result: list[Block] = []
    i = 0
    while i < len(page):
        found = _run(page, i) if _label(page[i]) else None
        if found is None:
            result.append(page[i])
            i += 1
            continue
        start, columns, rows = found
        cells = page[start : start + columns * (rows + 1)]
        lines = ["| " + " | ".join(_cell(b.text) for b in cells[:columns]) + " |"]
        lines.append("|" + " --- |" * columns)
        for r in range(1, rows + 1):
            row = cells[r * columns : (r + 1) * columns]
            lines.append("| " + " | ".join(_cell(b.text) for b in row) + " |")
        text = "\n".join(lines)
        result.extend(page[i:start])
        words = sum(b.words for b in cells)
        result.append(replace(cells[0], text=text, kind="table", words=words, source=text))
        i = start + len(cells)
    return tuple(result)
