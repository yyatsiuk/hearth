"""Resolve printed dates and period qualifiers into one name per figure column."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise

from hearth.engine.pdf_open_tables import Cell, line_cell
from hearth.engine.pdf_structure import Line

_MONTH = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|"
    r"Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?"
)
_YEAR = r"(?:19|20)\d{2}"
DAY = re.compile(rf"(?:{_MONTH}\s+\d{{1,2}}|\d{{1,2}}\s+{_MONTH}),?", re.I)
DATE = re.compile(rf"{DAY.pattern}\s+{_YEAR}", re.I)
PERIOD = re.compile(rf"{_YEAR}|{DATE.pattern}|[1-4]Q(?:\d{{2}}|{_YEAR})", re.I)
QUALIFIER = re.compile(
    rf"(?:(?:fiscal\s+)?(?:\w+\s+){{0,2}}(?:years?|months?|weeks?|quarters?)\s+ended"
    rf"|as\s+(?:of|at))(?:\s+{DAY.pattern})?",
    re.I,
)
_AUX = re.compile(r"notes?|(?:percent(?:age)? )?change|\$ O/\(U\)|O/\(U\) %", re.I)
_UNITS = re.compile(r"^\(?\$?\s*(?:amounts? |dollars? )?in (?:millions|billions|thousands)\b", re.I)


@dataclass(frozen=True, slots=True)
class PeriodHeader:
    start: int
    columns: tuple[Cell, ...]
    lines: tuple[Line, ...]


def _ranges(part: Cell, columns: Sequence[Cell], size: float) -> list[tuple[int, ...]]:
    """A block can be centered above its children or share the last child's right edge."""
    matches = []
    tolerance = size * 0.75
    for first, left in enumerate(columns):
        for last in range(first, len(columns)):
            right = columns[last]
            center = (left.center + right.center) / 2
            error = abs(center - part.center)
            if first == last:
                error = min(error, abs(right.right - part.right))
            if error <= tolerance:
                matches.append((error, tuple(range(first, last + 1))))
    matches.sort()
    if not matches:
        return []
    # A close second placement is not enough to establish a span.
    return [inds for error, inds in matches if error <= matches[0][0] + size * 0.4]


def _right_aligned(
    parts: Sequence[Cell], columns: Sequence[Cell], size: float
) -> list[tuple[int, ...]]:
    # A complete row of groups may print each label at the right edge of its last child.
    ends = [
        [i for i, col in enumerate(columns) if abs(col.right - part.right) <= size]
        for part in parts
    ]
    if any(len(end) != 1 for end in ends):
        return []
    boundaries = [-1, *(end[0] for end in ends)]
    if boundaries[-1] != len(columns) - 1 or any(a >= b for a, b in pairwise(boundaries)):
        return []
    groups = [tuple(range(a + 1, b + 1)) for a, b in pairwise(boundaries)]
    if any(group[0] == group[-1] for group in groups):
        return []
    if any(
        part.center < columns[group[0]].center for part, group in zip(parts, groups, strict=True)
    ):
        return []
    return groups


def _assign(parts: Sequence[Cell], columns: Sequence[Cell], size: float) -> list[tuple[int, ...]]:
    if all(part.text.casefold() == "percent" for part in parts):
        changes: list[tuple[int, ...]] = [
            (i,) for i, c in enumerate(columns) if c.text.casefold() == "change"
        ]
        return (
            changes
            if len(changes) == len(parts)
            and all(
                abs(columns[i].center - part.center) <= size * 0.75
                for part, (i,) in zip(parts, changes, strict=True)
            )
            else []
        )
    if groups := _right_aligned(parts, columns, size):
        return groups
    # Centered qualifiers have a unique span when their centers and the neighboring parts agree.
    choices = [_ranges(part, columns, size) for part in parts]
    solutions: list[list[tuple[int, ...]]] = [[]]
    for options in choices:
        solutions = [
            [*prior, option]
            for prior in solutions
            for option in options
            if not prior or prior[-1][-1] < option[0]
        ]
        if len(solutions) > 64:
            return []
    if any(QUALIFIER.fullmatch(part.text) or DAY.fullmatch(part.text) for part in parts):
        required = {i for i, col in enumerate(columns) if PERIOD.fullmatch(col.text)}
        solutions = [s for s in solutions if required <= {i for span in s for i in span}]
        # An interleaved comparison field cannot lead a period group.
        solutions = [s for s in solutions if all(span[0] in required for span in s)]
    return solutions[0] if len(solutions) == 1 else []


def _header_fragments(row: list[Line], columns: Sequence[Cell], size: float) -> list[Line]:
    return [
        line
        for line in row
        if line.bbox[0] >= columns[0].left - size * 3
        and (
            QUALIFIER.fullmatch(line.text)
            or DAY.fullmatch(line.text)
            or PERIOD.fullmatch(line.text)
            or line.text.casefold() == "percent"
        )
    ]


def _label(leaf: str, parts: list[tuple[str, tuple[int, ...]]]) -> str:
    groups: list[tuple[str, tuple[int, ...]]] = []
    for text, members in reversed(parts):
        if groups and members == groups[-1][1] and DAY.fullmatch(text):
            groups[-1] = (groups[-1][0] + " " + text, members)
        else:
            groups.append((text, members))
    labels = [text for text, _ in groups]
    if labels and (
        labels[-1].casefold() == "percent"
        or (DAY.fullmatch(labels[-1]) and len(groups[-1][1]) == 1)
    ):
        leaf = labels.pop() + " " + leaf
    return " / ".join([*labels, leaf])


def _leaves(row: list[Line], prior: list[Line], size: float) -> list[Line]:
    leaves = [line for line in row if PERIOD.fullmatch(line.text) or _AUX.fullmatch(line.text)]
    if not 2 <= len(leaves) <= 32 or sum(bool(PERIOD.fullmatch(line.text)) for line in leaves) < 2:
        return []
    if any(line not in leaves and line.bbox[2] >= leaves[0].bbox[0] for line in row):
        return []
    if prior and row[0].bbox[1] - prior[0].bbox[1] <= size * 1.6:
        # Some statements place the note-column label one line above the dates.
        note = [
            line
            for line in prior
            if line.text.casefold() == "note" and line.bbox[2] < leaves[0].bbox[0]
        ]
        if len(note) == 1 and not any(line.text.casefold() == "note" for line in leaves):
            leaves[:0] = note
    return leaves


def _levels(
    rows: list[list[Line]], end: int, leaves: list[Line], columns: tuple[Cell, ...], size: float
) -> list[tuple[int, list[Line], list[tuple[int, ...]]]] | None:
    levels: list[tuple[int, list[Line], list[tuple[int, ...]]]] = []
    for level in range(end - 1, max(-1, end - 4), -1):
        if rows[level + 1][0].bbox[1] - rows[level][0].bbox[1] > size * 3:
            break
        fragments = _header_fragments(
            [line for line in rows[level] if line not in leaves], columns, size
        )
        if not fragments:
            if any(line in leaves for line in rows[level]):
                continue
            break
        spans = _assign([line_cell(line) for line in fragments], columns, size)
        if not spans or any(
            line not in fragments and line not in leaves and line.bbox[2] >= columns[0].left
            for line in rows[level]
        ):
            return None
        # Lower groups must be wholly contained by any parent they touch.
        if any(
            parent[0] <= child[-1]
            and child[0] <= parent[-1]
            and not (parent[0] <= child[0] and child[-1] <= parent[-1])
            for _, _, children in levels
            for child in children
            for parent in spans
        ):
            return None
        levels.append((level, fragments, spans))
    return levels


def period_header(rows: list[list[Line]], end: int, size: float) -> PeriodHeader | None:
    leaves = _leaves(rows[end], rows[end - 1] if end else [], size)
    if not leaves:
        return None
    columns = tuple(line_cell(line) for line in leaves)
    if any(a.overlaps(b) for a, b in pairwise(columns)):
        return None
    levels = _levels(rows, end, leaves, columns, size)
    if levels is None or (not levels and all(re.fullmatch(_YEAR, col.text) for col in columns)):
        return None
    paths: list[list[tuple[str, tuple[int, ...]]]] = [[] for _ in columns]
    claimed = list(leaves)
    for _, fragments, spans in levels:
        covered = {i for span in spans for i in span}
        for line, span in zip(fragments, spans, strict=True):
            for i in span:
                paths[i].append((line.text, span))
            following = span[-1] + 1
            if (
                len(spans) > 1
                and len(span) > 1
                and QUALIFIER.fullmatch(line.text)
                and following < len(columns)
                and following not in covered
                and columns[following].text.casefold() == "change"
            ):
                paths[following].append((line.text, span))
        claimed.extend(fragments)
    names = [_label(col.text, path) for col, path in zip(columns, paths, strict=True)]
    if len(set(names)) != len(names):
        return None
    return PeriodHeader(
        levels[-1][0] if levels else end,
        tuple(Cell(col.left, col.right, name) for col, name in zip(columns, names, strict=True)),
        tuple(claimed),
    )
