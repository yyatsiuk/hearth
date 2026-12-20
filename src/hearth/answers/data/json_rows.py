"""A JSON record list as one line per record, within the reply's budget."""

from dataclasses import dataclass

from hearth.answers.data.json_cells import (
    TEXT_CUT,
    Cell,
    asked,
    cells,
    cut,
    describing,
    dotted,
    locating,
    naming_rank,
    upkeep,
)
from hearth.answers.data.json_facts import Facts, beside
from hearth.answers.data.json_records import Records
from hearth.answers.data.json_times import time_note
from hearth.structured.json_terms import Ask, Hit, chosen, field_hit, terms
from hearth.structured.tree import Data

# Five OpenAlex works fit in about 3,000 characters with the reply's header (case 1 of the
# 2026-11-26 brief); a longer list gets MIN_LINE a record, up to the caller's budget: 340
# holds an arXiv entry's title, id, both dates and first authors (research re-run).
ROWS_FLOOR = 2_000
MIN_LINE = 340
MAX_LINE = 600
_TIGHT_LINE = 120  # the narrowest line a whole list may squeeze into
QUERY_TEXT = 900  # a field the question names is cut at a sentence only beyond this
_LONG = 60  # a value longer than this yields its place to short fields
# Below this line width a description cut at 160 characters would fill half of every line,
# so it no longer leads the choice: twelve arXiv entries kept title, id, dates and authors
# within about 4,000 characters (2026-11-26 research re-run).
_DESCRIBE_LINE = 400
_SEP = " · "
_READ = 2_000  # records rendered for one reply
_NOTES = 600  # room kept for the notes under the rows


@dataclass(frozen=True, slots=True)
class Row:
    position: int
    cells: dict[str, Cell]
    name: str | None


@dataclass(frozen=True, slots=True)
class RowsReply:
    body: str
    shown: int
    total: int
    next_offset: int | None
    retry_chars: int | None = None


@dataclass(frozen=True, slots=True)
class _Plan:
    """The rows' share of the reply, each record line's room, and the other fields' room."""

    budget: int
    share: int
    rest: int
    asked: bool = False


def _row(position: int, item: Data) -> Row:
    found = {cell.label: cell for cell in cells(item)}
    ranked = [(rank, i, c.label) for i, c in enumerate(found.values()) if (rank := naming_rank(c))]
    return Row(position, found, min(ranked)[2] if ranked else None)


def _columns(rows: list[Row]) -> dict[str, list[Cell]]:
    columns: dict[str, list[Cell]] = {}
    for row in rows:
        for label, cell in row.cells.items():
            columns.setdefault(label, []).append(cell)
    return columns


def matching(columns: dict[str, list[Cell]], ask: Ask | None) -> dict[str, Hit]:
    if ask is None:
        return {}
    found: dict[str, Hit] = {}
    for label, column in columns.items():
        value = frozenset().union(*(field_hit(c.path, c.text, ask).value for c in column))
        hit = field_hit(column[0].path, "", ask)
        if hit.full or hit.partial or value:
            found[label] = Hit(hit.full, hit.partial, value)
    return chosen(found)


def _leading(columns: dict[str, list[Cell]], rows: list[Row], ask: Ask | None) -> list[str]:
    """Fields that say what a record is about lead its line when nothing else orders it.

    A question orders the line itself, and a list whose first field names the record
    already reads well in its own order.
    """
    first = next(iter(rows[0].cells.values()), None) if rows else None
    if ask is not None or first is None or naming_rank(first) is not None:
        return []
    return [label for label, column in columns.items() if describing(column[0])]


def _constant(column: list[Cell]) -> bool:
    """With four or more records, a value repeated in all of them says little per line."""
    filled = [cell for cell in column if not cell.empty]
    naming = naming_rank(column[0]) is not None
    return len(filled) >= 4 and len({cell.text for cell in filled}) == 1 and not naming


def _rank(
    column: list[Cell], order: int, *, leads: bool = False, narrow: bool = False
) -> tuple[int, ...]:
    """Fields in most records first, those that lead first among them (in narrow lines only
    short ones); then short, varying, shallow ones; then source order."""
    filled = [cell for cell in column if not cell.empty]
    naming = naming_rank(column[0]) is not None
    # A typical value, not the longest: one long author list does not make the field long.
    sizes = sorted(len(cell.shown(TEXT_CUT)) for cell in filled)
    long = (sizes[len(sizes) // 2] if sizes else 0) > _LONG
    deep = column[0].depth > 1 and not naming
    first = leads and not (narrow and long)
    # Where a record is and which one it is outrank other fields; upkeep dates come last.
    tier = 0 if locating(column[0]) else 2 if upkeep(column[0]) else 1
    return (-len(filled), not first, long, tier, _constant(column), deep, order)


def _pair(label: str, text: str) -> str:
    return f"{label}: {text}" if label else text


def _lead(row: Row, matched: list[str], share: int) -> list[str]:
    """The fields the question names, sharing the record's room, then the record's name."""
    name = (
        [_pair(row.name, row.cells[row.name].shown(TEXT_CUT))]
        if row.name and row.name not in matched
        else []
    )
    present = [label for label in matched if label in row.cells]
    room = share - len(f"[{row.position}] ") - sum(len(p) + len(_SEP) for p in name)
    pairs: list[str] = []
    for index, label in enumerate(present):
        size = min(QUERY_TEXT, max(60, room // (len(present) - index) - len(label) - 5))
        pairs.append(_pair(label, asked(row.cells[label], size)))
        room -= len(pairs[-1]) + len(_SEP)
    return [*pairs, *name]


def _line(row: Row, lead: list[str], labels: list[str]) -> str:
    rest = [
        _pair(label, row.cells[label].shown(TEXT_CUT))
        for label in labels
        if label in row.cells and label != row.name
    ]
    return f"[{row.position}] " + _SEP.join([*lead, *rest])


def _first_field(row: Row) -> str:
    cell = min(row.cells.values(), key=lambda cell: (cell.label != row.name, cell.empty))
    return f"[{row.position}] " + _pair(cell.label, cell.shown(TEXT_CUT))


def _pick(
    rows: list[Row], leads: dict[int, list[str]], ranked: list[str], plan: _Plan
) -> list[str]:
    """Columns, best first, while every record's line stays within its room."""
    sizes = {row.position: len(_line(row, leads[row.position], [])) for row in rows}
    # The asked fields come on top of the room the other fields share.
    caps = {k: (v + plan.rest if plan.asked else plan.share) for k, v in sizes.items()}
    picked: list[str] = []
    refused = False  # once a field is refused, a field most records lack cannot take room
    for label in ranked:
        present = sum(not row.cells[label].empty for row in rows if label in row.cells)
        if refused and present * 2 < len(rows):
            break
        grown = {
            row.position: sizes[row.position]
            + len(_SEP)
            + len(_pair(label, row.cells[label].shown(TEXT_CUT)))
            for row in rows
            if label in row.cells and label != row.name
        }
        if grown and all(size <= caps[position] for position, size in grown.items()):
            sizes.update(grown)
            picked.append(label)
        elif grown:
            refused = True
    return picked


def _score(row: Row, matched: dict[str, Hit], ask: Ask | None) -> int:
    if ask is None:
        return 0
    words: set[str] = set()
    for label, cell in row.cells.items():
        if cell.empty:
            continue
        if label in matched:
            words |= matched[label].full | matched[label].partial
        if len(cell.text) <= 300:
            words |= terms(cell.text) & ask.words
    return len(words)


def _choose(
    rows: list[Row], lines: dict[int, str], room: int, ask: Ask | None, matched: dict[str, Hit]
) -> list[Row]:
    """Records in source order while they fit; with a question, matching records first."""
    order = sorted(rows, key=lambda r: (-_score(r, matched, ask), r.position)) if ask else rows
    kept: list[Row] = []
    used = 0
    for row in order:
        size = len(lines[row.position]) + (1 if kept else 0)
        if used + size > room:
            if ask is None:
                break
            continue
        kept.append(row)
        used += size
    return sorted(kept, key=lambda r: r.position)


def _note(title: str, names: list[str], size: int = 240) -> str:
    if not names:
        return ""
    kept: list[str] = []
    for name in names:
        if len(title) + len(", ".join([*kept, name])) + 12 > size:
            break
        kept.append(name)
    more = len(names) - len(kept)
    return cut(f"{title}{', '.join(kept)}{f' (+{more:,} more)' if more else ''}.", size)


def _plan(limit: int, head: int, rows: int, ask: Ask | None) -> _Plan:
    room = max(1, limit - head - 1 - min(_NOTES, limit // 4))
    count = max(1, rows)
    budget = min(room, max(ROWS_FLOOR, count * MIN_LINE))
    fit = budget // count
    # A list that can fit whole in narrower lines does; a longer one keeps readable lines
    # and pages by offset.
    line = min(budget, fit if _TIGHT_LINE <= fit < MIN_LINE else min(MAX_LINE, max(MIN_LINE, fit)))
    if not ask:
        return _Plan(budget, line, line)
    # Every record first: the asked fields shrink to their share before records drop, and
    # the other fields keep the room they have without a question.
    share = min(QUERY_TEXT + MAX_LINE, max(MIN_LINE // 2, room // count))
    return _Plan(room, share, min(line, share), asked=True)


def _head(found: Records, shown: int, start: int, notes: tuple[str, ...]) -> str:
    total = len(found.items)
    count = (
        f"records {start:,}-{start + shown - 1:,} of {total:,} shown"
        if start and shown
        else f"{shown:,} of {total:,} records shown"
    )
    return " ".join(filter(None, (f"{dotted(found.path)}: {count}.", *notes)))


def _times(rows: list[Row], labels: list[str]) -> str:
    """The note on fields read from epoch times or compact dates, once for all records."""
    return time_note(
        (label, row.cells[label].unit)
        for row in rows
        for label in (*labels, *([row.name] if row.name else []))
        if label in row.cells
    )


def rows_view(found: Records, info: Facts, limit: int, start: int, ask: Ask | None) -> RowsReply:
    total = len(found.items)
    rows = [_row(start + i, item) for i, item in enumerate(found.items[start : start + _READ])]
    columns = _columns(rows)
    position = {label: i for i, label in enumerate(columns)}
    matched = matching(columns, ask)
    source, paging, others = info.source, info.paging, info.others
    estimate = _head(found, total, start, (source, paging, _times(rows, list(columns))))
    plan = _plan(limit, len(estimate), len(rows), ask)
    order = sorted(
        matched, key=lambda k: (ask.position(matched[k].words) if ask else 0, position[k])
    )
    leads = {row.position: _lead(row, order, plan.share) for row in rows}
    candidates = rows if ask else rows[: max(1, plan.budget // plan.share + 1)]
    # Fields are weighed over the records that can be shown.
    columns = _columns(candidates)
    first = _leading(columns, candidates, ask)
    ranked = sorted(
        (k for k in columns if k not in matched and any(not c.empty for c in columns[k])),
        key=lambda k: _rank(
            columns[k], position[k], leads=k in first, narrow=plan.share < _DESCRIBE_LINE
        ),
    )
    fitted = _pick(candidates, leads, ranked, plan)
    # The fields that describe a record come first, then the rest in the source's order with
    # a value repeated in every record last.
    rest = sorted(
        (k for k in fitted if k not in first), key=lambda k: (_constant(columns[k]), position[k])
    )
    picked = [k for k in first if k in fitted] + rest
    # Lines shorter than their room leave space for more records than were weighed.
    candidates = rows if ask else rows[: max(len(candidates), plan.budget // 12)]
    lines = {row.position: _line(row, leads[row.position], picked) for row in candidates}
    # A row with none of the picked columns still needs a value before its offset advances.
    if ask is None:
        for row in candidates:
            if lines[row.position] == f"[{row.position}] ":
                lines[row.position] = _first_field(row)
    kept = _choose(candidates, lines, plan.budget, ask, matched)
    if not kept and candidates:
        if ask is None:
            # If the header and one row cannot fit together, spend the budget on the row.
            line = _first_field(candidates[0])
            if len(line) > limit:
                return RowsReply("", 0, total, start, retry_chars=len(line))
            return RowsReply(line, 1, total, start + 1 if start + 1 < total else None)
        kept = [candidates[0]]
        lines[kept[0].position] = cut(lines[kept[0].position], plan.budget)
    contiguous = not ask and [r.position for r in kept] == list(range(start, start + len(kept)))
    following = start + len(kept)
    body = "\n".join(
        filter(
            None,
            (
                _head(found, len(kept), start, (source, paging, _times(kept, [*order, *picked]))),
                *(lines[row.position] for row in kept),
                *_notes(columns, ranked, picked, kept),
                beside(others),
            ),
        )
    )
    after = following if contiguous and following < total else None
    return RowsReply(cut(body, limit), len(kept), total, after)


def _notes(
    columns: dict[str, list[Cell]], ranked: list[str], picked: list[str], kept: list[Row]
) -> tuple[str, ...]:
    """Name what the lines leave out: nothing is dropped silently."""
    named = {row.name for row in kept}
    left = [label for label in ranked if label not in picked and label not in named]
    empty = [label for label, column in columns.items() if label and all(c.empty for c in column)]
    long = any(
        len(row.cells[label].text) > TEXT_CUT and not row.cells[label].items
        for row in kept
        for label in (*picked, *([row.name] if row.name else []))
        if label in row.cells
    )
    return (
        _note("Fields left out to fit: ", left),
        _note("Empty in every record: ", empty),
        f"Text over {TEXT_CUT} characters is cut (…)." if long else "",
    )


def names_a_field(found: Records, ask: Ask) -> bool:
    """Whether the question names a field of the records (not only words in their values)."""
    rows = [_row(i, item) for i, item in enumerate(found.items[:200])]
    hits = (field_hit(column[0].path, "", ask) for column in _columns(rows).values())
    return any(hit.full or hit.partial for hit in hits)
