"""Shared column and adjacent caption boundaries for focused table excerpts."""

import re
from collections.abc import Sequence
from typing import TYPE_CHECKING

from hearth.text.period_text import QUALIFIER

if TYPE_CHECKING:
    from hearth.answers.passages.blocks import Block

NUMBER_CELL = re.compile(r"^(?:[$+\u2212-]|\\-)?\s*[\d.,]+(?:\s*[%$])?$")
_BOLD = re.compile(r"\*\*(?:\\.|[^*\\])+\*\*")
_EMPHASIZED = re.compile(r"\*{1,3}[^*]+\*{1,3}")
_UNIT = re.compile(
    r"\b(?:in\s+(?:\w+\s+)?(?:thousands?|millions?|billions?|trillions?|"
    r"kilograms?|grams?|kilometers?|miles?|meters?|dollars?|euros?|percent|USD)|"
    r"(?:amounts?|figures?|values?)\s+in\b)",
    re.I,
)
_ASIDE = re.compile(r"[*_]{0,2}\([^()]*\)[*_]{0,2}")
_RULE = re.compile(r"(?:-{3,}|_{3,}|\*{3,})")
# "Table 3: General top 5 ranks for Topic and Intent." names the table below it, period or not.
NUMBERED_CAPTION = re.compile(
    r"^\**(?:Table|(?:Table|Exhibit|Schedule)\s+[A-Z]?\d+[A-Za-z]?)\**\s*[.:]", re.I
)
_MAX_HEADER_LINES = 8


def uniform_cells(cells: tuple[str, ...]) -> bool:
    return len(cells) > 1 and bool(cells[0]) and all(c == cells[0] for c in cells)


def _styled_header(top: tuple[str, ...], row: tuple[str, ...]) -> bool:
    if all(_BOLD.fullmatch(cell) for cell in row if cell):
        return True
    # A spanning title can precede a units cell in italics and bold column names.
    # Italic styling alone also occurs in ordinary data rows.
    return bool(
        uniform_cells(top)
        and _EMPHASIZED.fullmatch(row[0])
        and any(row[1:])
        and all(_BOLD.fullmatch(cell) for cell in row[1:] if cell)
    )


_LONG_CELL = 80


def table_header_end(rows: Sequence[tuple[str, ...]]) -> int:
    top = rows[0]
    count = 2
    for cells in rows[2 : 2 + _MAX_HEADER_LINES]:
        if len(cells) != len(top) or not any(cells):
            break
        if uniform_cells(top) and not cells[0] and cells[1]:
            break
        if not cells[0] and any(len(cell) > _LONG_CELL for cell in cells[1:]):
            # A sentence-long cell is an answer, not a column label (dir.ca.gov's FAQ
            # table: question rows and answer rows were all read as its header).
            break
        # Government spreadsheets and financial statements commonly place dates
        # under a group of column names after the GFM separator.
        if cells[0] and not (
            cells[0] == top[0]
            or (
                count == 2
                and _styled_header(top, cells)
                and not any(NUMBER_CELL.fullmatch(c.strip("*")) for c in cells)
            )
            or (sum(map(bool, top)) == 1 and not any(NUMBER_CELL.match(cell) for cell in cells[1:]))
        ):
            break
        count += 1
        top = cells
    return count


def explicit_caption(text: str) -> bool:
    """The Markdown emitter writes HTML captions as Pandoc table captions."""
    return text.lstrip().startswith("Table: ")


def is_table_qualifier(text: str) -> bool:
    return bool(explicit_caption(text) or _UNIT.search(text) or QUALIFIER.match(text.strip("*_()")))


def table_caption(page: Sequence["Block"], i: int) -> tuple["Block", ...]:
    parts: list[Block] = []
    for previous in reversed(page[max(0, i - 3) : i]):
        text = previous.text.strip()
        if previous.path != page[i].path or previous.kind != "prose" or not text:
            break
        if _RULE.fullmatch(text) and not parts:
            continue
        if explicit_caption(text):
            parts.append(previous)
            break
        qualifier = is_table_qualifier(text)
        # A caption can be split for size; its sentences share one source paragraph.
        source = previous.source or text
        if NUMBERED_CAPTION.match(source) and len(source) <= 300 and "\n" not in source:
            pieces = [b for b in page[max(0, i - 6) : i] if b.source == source]
            parts.extend(reversed(pieces or [previous]))
            break
        if (
            len(text) > 130
            or ("\n" in text and not all(is_table_qualifier(line) for line in text.splitlines()))
            or text.startswith(("<!--", "[", "-", "!"))
            or (text.startswith("$") and not qualifier)
            or (text.endswith((".", "?", "!")) and not qualifier)
        ):
            break
        parts.append(previous)
        # "Statements of income", "(in millions)", "(unaudited)": two asides name no table.
        if len(parts) == 2 and not all(_ASIDE.fullmatch(p.text.strip()) for p in parts):
            break
    return tuple(reversed(parts))
