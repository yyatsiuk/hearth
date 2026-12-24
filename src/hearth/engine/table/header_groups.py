"""Group labels written above a header whose own labels repeat.

A state report heads its columns in three rows: the measure or group ("Race"), the group's
parts ("White", "Asian") and "Number | Percent" under each part. The last row fills the most
cells, so it is the header, and a reply showed ten columns called Number (recorded agent runs,
2026-12-23). When a header repeats a label, the rows right above it are read as its groups.
"""

from collections import Counter
from collections.abc import Callable, Sequence

type Row = Sequence[object]


def _spread(row: Sequence[str], starts: set[int]) -> list[str]:
    """Each label over the blank cells after it, up to where any label at or above begins."""
    spread, label = [], ""
    for i, text in enumerate(row):
        if text or i in starts:
            label = text
        spread.append(label)
    return spread


def grouped(
    header: Row,
    above: Sequence[Row],
    text: Callable[[object], str],
    label: Callable[[object], bool],
) -> list[str] | None:
    """The header's names with their groups before them; None when no row above is a group row.

    `above` holds the rows before the header, nearest last. A title or a note fills one cell
    and ends the search, as does a row that holds a number.
    """
    own = [text(value) for value in header]
    if not any(count > 1 for name, count in Counter(own).items() if name):
        return None
    rows: list[list[str]] = []
    for row in reversed(above):
        given = [value for value in row if text(value)]
        if len(given) < 2 or not all(label(value) for value in given):
            break
        rows.append([text(row[i]) if i < len(row) else "" for i in range(len(own))])
    if not rows:
        return None
    starts: set[int] = set()
    parts: list[list[str]] = []
    for cells in reversed(rows):  # the widest groups first: a part never crosses its group
        starts |= {i for i, value in enumerate(cells) if value}
        parts.append(_spread(cells, starts))
    return [" ".join(dict.fromkeys(filter(None, names))) for names in zip(*parts, own, strict=True)]
