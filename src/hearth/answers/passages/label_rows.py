"""Rows an infobox or grouped list labels with a row whose value cells are empty."""

import re
from collections.abc import Sequence
from itertools import takewhile

# A sub-item marker in a table's first cell.
BULLET = re.compile(r"^(?:[\u2022\u00b7\u25aa\u2023\u25e6\u2219]|[-\u2013*+]\s)")
_HEADING = re.compile(r"^#{1,6}\s+")
_MAX_LABELLED = 6
_MAX_PLAIN_WORDS = 6
_MAX_LABELLED_LINES = 8
_MAX_CONTINUED_LINES = 4


def label_only(parts: Sequence[str]) -> bool:
    """A named row whose value cells are all empty: "| Population (2018 census) |  |"."""
    return (
        len(parts) > 1
        and bool(parts[0])
        and parts[0][0].isalpha()
        and not any(parts[1:])
        and not _HEADING.match(parts[0])
    )


def field_heading(parts: Sequence[str]) -> bool:
    """A comparison table's field heading across every column: "| ### Battery |  |".

    The heading is written once or mirrored in each column, and the row beneath it holds
    the values it names (the same pairing table_blocks makes for a whole table).
    """
    return (
        len(parts) > 1
        and bool(_HEADING.match(parts[0]))
        and all(cell in ("", parts[0]) for cell in parts[1:])
    )


def _plain(label: str) -> bool:
    """A short name, not a line of text, a link or a figure that spilled out of its cell."""
    return len(label.split()) <= _MAX_PLAIN_WORDS and "](" not in label and ":" not in label


def _names_repeat(cells: Sequence[Sequence[str]], heads: Sequence[int]) -> bool:
    """Whether a row name stands under two different label rows."""
    seen: set[str] = set()
    for head, end in zip(heads, (*heads[1:], len(cells)), strict=True):
        names = {cells[j][0] for j in range(head + 1, end) if cells[j][0]}
        if names & seen:
            return True
        seen |= names
    return False


def label_scopes(cells: Sequence[Sequence[str]]) -> dict[int, tuple[int, ...]]:
    """The rows each label-only row labels, by row index.

    "| Population (2018 census) |  |" stands above "| \u2022 Total | 31,200 |": a reply holding
    one without the other answers nothing. Sub-items marked with a bullet end at the first
    row that has none; unmarked ones run to the next label row, but only where the same row name
    stands under two labels ("Monday to Friday" under Summer and under Winter). Without that, a
    row with an empty cell is a row whose value is missing, and its neighbours are not its own.
    """
    heads = [i for i, parts in enumerate(cells) if label_only(parts)]
    if not heads:
        return {}
    several = _names_repeat(cells, heads)
    scopes: dict[int, tuple[int, ...]] = {}
    for n, head in enumerate(heads):
        end = heads[n + 1] if n + 1 < len(heads) else len(cells)
        below = range(head + 1, end)
        if below and BULLET.match(cells[below[0]][0]):
            kids = tuple(
                takewhile(lambda j: not cells[j][0] or bool(BULLET.match(cells[j][0])), below)
            )
        else:
            plain = several and _plain(cells[head][0])
            kids = tuple(below[:_MAX_LABELLED]) if plain else ()
        if kids:
            scopes[head] = kids
    return scopes


def continues(record: Sequence[Sequence[str]], parts: Sequence[str]) -> bool:
    """Whether a row joins the record above it (its first row is `record[0]`)."""
    top = record[0]
    if not top[0]:
        return False
    if field_heading(top):
        # A reply holding the heading without its values row names a field and answers nothing.
        if len(record) == 1:
            return not field_heading(parts) and any(parts)
        record = record[1:]
        top = record[0]
        if not top[0]:
            return False
    empty_first = not parts[0] and any(parts)
    if label_only(top):
        # An infobox label keeps the bullet rows beneath it.
        return len(record) < _MAX_LABELLED_LINES and (empty_first or bool(BULLET.match(parts[0])))
    return len(record) < _MAX_CONTINUED_LINES and empty_first
