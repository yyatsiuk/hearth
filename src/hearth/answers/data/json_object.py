"""One JSON object as labelled lines of its leaves by path, the asked ones first."""

from dataclasses import dataclass

from hearth.answers.data.json_cells import (
    TEXT_CUT,
    Cell,
    asked,
    cells,
    cut,
    dotted,
    naming_rank,
    scalar_text,
)
from hearth.answers.data.json_records import weight
from hearth.answers.data.json_rows import QUERY_TEXT, matching
from hearth.answers.data.json_times import time_note
from hearth.structured.json_terms import Ask, field_hit
from hearth.structured.tree import Data, Path

# A work's title, authors, journal, dates, DOI, licence and citation count fit with room to
# spare (Crossref's api.crossref.org/works/<doi>, 2026-11-26 brief, case 8).
OBJECT_CHARS = 3_000


@dataclass(frozen=True, slots=True)
class ObjectReply:
    body: str
    example: str  # a list's source path, to show how to read one value whole


def _base(value: dict[str, Data]) -> str | None:
    """The one object that holds most of the document when the rest are short scalars."""
    objects = [key for key, child in value.items() if isinstance(child, dict)]
    lists = [key for key, child in value.items() if isinstance(child, list)]
    if len(objects) != 1 or lists:
        return None
    return objects[0] if weight(value[objects[0]]) * 2 > weight(value) else None


def _line(cell: Cell, size: int) -> str:
    return f"{cell.label}: {cell.shown(size)}" if cell.label else cell.shown(size)


def _priority(cell: Cell, order: int) -> tuple[int, int]:
    # Fields of the object itself before its nested parts, except names and titles.
    return (int(cell.depth > 1 and naming_rank(cell) is None), order)


def _note(title: str, names: list[str], size: int = 240) -> str:
    if not names:
        return ""
    text = title + ", ".join(names)
    return text + "." if len(text) < size else cut(text, size - 12) + f" ({len(names):,} in all)."


def object_view(
    value: dict[str, Data],
    limit: int,
    ask: Ask | None,
    at: Path | None = None,
    said: frozenset[str] = frozenset(),
) -> ObjectReply | None:
    """None when the labelled lines would show less than half of the leaves.

    `at` names the source path of a lone record shown this way. `said` holds the labels of
    empty fields the caller already names, so the note on empty fields leaves them out.
    """
    key = None if at is not None else _base(value)
    target = value[key] if key is not None else value
    assert isinstance(target, dict)
    found = cells(target)
    filled = [cell for cell in found if not cell.empty]
    hits = matching({cell.label: [cell] for cell in filled}, ask)
    first = sorted(
        (cell for cell in filled if cell.label in hits),
        key=lambda c: ask.position(hits[c.label].words) if ask else 0,
    )
    lead = [f"{cell.label}: {asked(cell, QUERY_TEXT)}" for cell in first]
    head = _header(value, key) if at is None else _record_header(value, at)
    # The note on epoch times sits in the header once; its longest form is reserved here.
    reserve = len(time_note((cell.label, cell.unit) for cell in filled)) + 1
    budget = min(limit, OBJECT_CHARS + sum(len(line) + 1 for line in lead)) - len(head) - reserve
    room = budget - sum(len(line) + 1 for line in lead) - min(480, budget // 4)
    rest = [cell for cell in filled if cell.label not in hits]
    shown: set[str] = set()
    for _, cell in sorted(enumerate(rest), key=lambda item: _priority(item[1], item[0])):
        if (size := len(_line(cell, TEXT_CUT)) + 1) <= room:
            shown.add(cell.label)
            room -= size
    if len(shown) + len(lead) < len(filled) / 2:
        return None
    lines = [*lead, *(_line(cell, TEXT_CUT) for cell in rest if cell.label in shown)]
    left = [cell.label for cell in rest if cell.label not in shown]
    long = any(len(c.text) > TEXT_CUT and not c.items for c in rest if c.label in shown)
    notes = (
        _note("Left out to fit: ", left),
        _note("Empty: ", [c.label for c in found if c.empty and c.label and c.label not in said]),
        f"Text over {TEXT_CUT} characters is cut (…)." if long else "",
    )
    times = time_note((c.label, c.unit) for c in filled if c.label in hits or c.label in shown)
    body = "\n".join(filter(None, (" ".join(filter(None, (head, times))), *lines, *notes)))
    lists = [cell.label for cell in filled if cell.items and cell.total > len(cell.items[:3])]
    base = dotted(at if at is not None else (key,) if key is not None else ()) + "."
    return ObjectReply(cut(body, limit), base + lists[0] if lists else "")


def _record_header(value: dict[str, Data], at: Path) -> str:
    fields = f"{len(value):,} field{'s' if len(value) != 1 else ''}"
    return f"{dotted(at)}: the only record, {fields}; the labels below are paths under it."


def _header(value: dict[str, Data], key: str | None) -> str:
    if key is None:
        return ""
    scalars = " · ".join(
        f"{dotted((name,))}: {cut(scalar_text(child), 80)}"
        for name, child in value.items()
        if name != key
    )
    target = value[key]
    count = len(target) if isinstance(target, dict) else 0
    where = f"{dotted((key,))}: {count:,} fields; the labels below are paths under it."
    return "\n".join(filter(None, (scalars, where)))


def names_a_field(value: dict[str, Data], ask: Ask) -> bool:
    key = _base(value)
    target = value[key] if key is not None else value
    hits = (field_hit(cell.path, "", ask) for cell in cells(target) if not cell.empty)
    return any(hit.full or hit.partial for hit in hits)
