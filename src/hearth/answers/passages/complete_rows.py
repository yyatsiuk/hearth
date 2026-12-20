"""Every row of a table whose rows the question asks about as a group, not by name.

A question that counts, ranks or compares ("rivers longer than 500 km", "stations opened")
cannot be answered from the few rows a word match picked: one missing row changes the count.
When the selection shows only some rows of such a table and the whole table fits the budget
with its prose columns left out, the table is shown whole: the same rows in source order, the
columns that identify a row and carry its values, a line naming the columns left out.
Tables that share their column names under one page are one list (a table a year): they are
completed together. A list that cannot fit keeps the rows it had.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass, replace

from hearth.answers.passages.blocks import Block, assemble
from hearth.answers.passages.excerpt import Selection
from hearth.answers.passages.latest_rows import dated_question
from hearth.answers.passages.list_requests import nouns
from hearth.answers.passages.table_blocks import IMAGE, LINK_TARGET, Table, parse_tables
from hearth.answers.passages.tables import Question
from hearth.engine.content import word_count
from hearth.output.sections import strip_links
from hearth.text.markdown_cells import cells

_MIN_ROWS = 6  # a shorter list is shown whole already
_MEMBER_ROWS = 5  # a smaller table is a legend or a key, not part of a list
_SHORT = 40  # a column whose long cells pass this holds prose, not values
_MIN_FILL = 0.1  # fewer filled cells than this share of the rows is a spacer
# The shortest row a list can print ("|  |" and a line break): more rows than the budget holds
# at that size cannot fit, so a long list is passed over before any work on it.
_MIN_ROW_CHARS = 5
# Words that ask for rows without saying what the rows are about.
_GENERIC = frozenset(
    ("all", "every", "each", "list", "show", "table", "row", "column", "number", "count", "total",
     "many", "much", "rank", "ranking", "top", "high", "low", "most", "least", "largest",
     "smallest", "first", "last", "latest", "current", "name", "data", "information", "info",
     "page", "wikipedia")
)  # fmt: skip
# A column of pictures or footnote marks carries no value a question asks for.
_NOT_VALUES = frozenset(
    ("image", "photo", "picture", "flag", "logo", "map", "ref", "cite", "source")
)
_ROW_WORDS = frozenset(("no", "number", "rank", "row", "item", "entry", "place", "position"))
_SEPARATOR = re.compile(r":?-+:?")
_LETTER = re.compile(r"[^\W\d_]")
_DIGITS = re.compile(r"[^\w]|\\")


def _terms(text: str, *, numbers: bool = False) -> frozenset[str]:
    """The words of a text, singular; a number only when asked for."""
    words = tuple(Question.parse(text).words)
    return nouns(text, lambda _: words) | (
        frozenset(w for w in words if w.isdecimal()) if numbers else frozenset()
    )


def _plain(cell: str) -> str:
    """A cell as the page's reader measures it: a link keeps its marks, a picture is nothing."""
    return " ".join(IMAGE.sub("", LINK_TARGET.sub("]", cell)).split())


def _text(cell: str) -> str:
    """A cell as it is shown: a link is its label, a picture is nothing."""
    return " ".join(strip_links(IMAGE.sub("", cell)).split())


@dataclass(frozen=True, slots=True)
class _Shape:
    names: tuple[str, ...]
    stats: tuple[tuple[float, int], ...]  # per column: share of rows filled, p90 text length
    short: frozenset[str]  # every term printed in a short cell of the tables
    rows: int  # data lines in all the tables
    name: int  # the first column of words: what the rows are called
    numbers: frozenset[str]  # the numbers the label column counts its rows by ("No." 1..25)


def _lines(table: Table) -> list[str]:
    """Every data line of the source table in page order, as the page wrote it."""
    return table.block.text.splitlines()[len(table.headers) :]


def _shape(tables: Sequence[Table]) -> _Shape:
    names = tuple(_plain(c) for c in cells(tables[0].headers[0]))
    parsed = [cells(line) for table in tables for line in _lines(table)]
    stats, short, name = [], set[str](), -1
    for j in range(len(names)):
        values = [_plain(p[j]) for p in parsed if j < len(p)]
        words = sum(1 for v in values if _LETTER.search(v))
        if name < 0 and words >= 0.6 * max(1, len(parsed)):
            name = j
        filled = sorted(len(v) for v in values if v)
        p90 = filled[int(0.9 * (len(filled) - 1))] if filled else 0
        stats.append((len(filled) / max(1, len(parsed)), p90))
        for value in values:
            if len(value) <= _SHORT:
                # A bare number is a value; a number beside words ("Site 17") names the row.
                short |= _terms(value, numbers=True) if _LETTER.search(value) else frozenset()
    label = tables[0].label_column
    numbers = frozenset(
        digits
        for p in parsed
        if label < len(p) and (digits := _DIGITS.sub("", _plain(p[label]))) and digits.isdecimal()
    )
    return _Shape(names, tuple(stats), frozenset(short), len(parsed), max(name, 0), numbers)


def _heading_terms(tables: Sequence[Table]) -> frozenset[str]:
    text = " ".join(
        " ".join((*(h.title for h in t.block.path), t.caption, t.headers[0])) for t in tables
    )
    return _terms(text)


def _by_name(tables: Sequence[Table], shape: _Shape, q: Question) -> bool:
    """Whether the question names a row: a word that is no heading and no column but is a value."""
    skip = _GENERIC | _heading_terms(tables)
    # A number names a row only beside a name ("Site 17"); alone it is a value to compare.
    asked = (_terms(" ".join(q.words)) | _terms(" ".join(q.names), numbers=True)) - skip
    own = frozenset(t for name in shape.names for t in _terms(name, numbers=True))
    return bool((asked - own) & shape.short) or _numbered(q, shape, own | _heading_terms(tables))


def _numbered(q: Question, shape: _Shape, nouns_of_rows: frozenset[str]) -> bool:
    """Whether a number follows a word for the rows ("holding 10"), not "between 19 and 20"."""
    for number in q.words & shape.numbers:
        for before in re.finditer(rf"(\w+)[\s#.:-]*\b{number}\b", q.raw):
            if _terms(before[1]) & (nouns_of_rows | _ROW_WORDS):
                return True
    return False


def _wanted(shape: _Shape, q: Question) -> frozenset[int]:
    asked = _terms(" ".join(q.words)) - _GENERIC
    return frozenset(j for j, name in enumerate(shape.names) if _terms(name) & asked)


def _keep(label: int, shape: _Shape, wanted: frozenset[int]) -> tuple[int, ...]:
    keep = set(wanted) | {label, shape.name}
    for j, (fill, width) in enumerate(shape.stats):
        if fill >= _MIN_FILL and width <= _SHORT and not _terms(shape.names[j]) & _NOT_VALUES:
            keep.add(j)
    return tuple(sorted(keep))


def _thinner(
    keep: tuple[int, ...], shape: _Shape, protected: frozenset[int]
) -> tuple[int, ...] | None:
    spare = [j for j in keep if j not in protected]
    if not spare:
        return None
    gone = max(spare, key=lambda j: shape.stats[j][1])
    return tuple(j for j in keep if j != gone)


def _line(line: str, keep: Sequence[int]) -> str:
    row = cells(line)
    return "| " + " | ".join(_text(row[j]) if j < len(row) else "" for j in keep) + " |"


def _narrow(lines: Sequence[str], keep: Sequence[int]) -> list[str]:
    rule = "|" + " --- |" * len(keep)
    return [
        rule if all(_SEPARATOR.fullmatch(c) for c in cells(x)) else _line(x, keep) for x in lines
    ]


def _note(shape: _Shape, keep: Sequence[int]) -> str:
    # A name the page repeats (one "Year" per season) is listed once: a caller can only name it.
    left = list(
        dict.fromkeys(
            shape.names[j] for j in range(len(shape.names)) if j not in keep and shape.names[j]
        )
    )
    text = f"All {shape.rows} rows shown"
    if left:
        text += f"; columns left out: {', '.join(left)} (name one in the query to include it)"
    return f"[{text}.]"


def _whole(table: Table, keep: Sequence[int], note: str) -> Block:
    lines = _narrow([*table.headers, *_lines(table)], keep)
    text = "\n\n".join(filter(None, (table.caption, "\n".join(lines), note)))
    block, first = table.block, table.caption_start or table.block
    return replace(
        block,
        text=text,
        source=text,
        read_anchor=next(iter(_lines(table)), ""),
        start=first.start,
        word_start=first.word_start,
        words=word_count(text),
        source_end_word=block.word_start + block.words,
        omitted_records=0,
    )


def _span(table: Table) -> tuple[int, int]:
    first = table.caption_start or table.block
    return first.start, table.block.start + len(table.block.text)


def _inside(table: Table, visible: Sequence[Block]) -> list[Block]:
    low, high = _span(table)
    return [b for b in visible if low <= b.start < high]


def _shown_rows(inside: Sequence[Block]) -> int:
    """The table lines the blocks print, not counting a header printed above the rows."""
    total = 0
    for block in inside:
        lines = [line for line in block.text.splitlines() if line.startswith("|")]
        rule = next(
            (
                i
                for i, line in enumerate(lines)
                if all(_SEPARATOR.fullmatch(c) for c in cells(line))
            ),
            -1,
        )
        total += len(lines) - (rule + 1)
    return total


def _partial(table: Table, inside: Sequence[Block]) -> bool:
    return any(b.omitted_records for b in inside) or _shown_rows(inside) < len(_lines(table))


def _blocks(group: Sequence[Table], keep: Sequence[int], shape: _Shape) -> tuple[Block, ...]:
    return tuple(
        _whole(t, keep, _note(shape, keep) if n == len(group) - 1 else "")
        for n, t in enumerate(group)
    )


def _fit(
    group: Sequence[Table], shape: _Shape, q: Question, rest: Sequence[Block], limit: int
) -> tuple[Block, ...] | None:
    wanted = _wanted(shape, q)
    label = group[0].label_column
    keep = _keep(label, shape, wanted)
    protected = wanted | {label, shape.name}
    if set(keep) <= protected - wanted:
        return None  # nothing but names: a grid of long cells is better read as the page has it
    floor = sorted(protected)
    if sum(len(x) + 1 for t in group for x in _narrow(_lines(t), floor)) > limit:
        return None  # even the columns that must stay do not fit: no thinner list will
    while True:
        added = _blocks(group, keep, shape)
        trial = tuple(sorted((*rest, *added), key=lambda b: b.start))
        if len(assemble(trial)[0]) <= limit:
            return added
        thinner = _thinner(keep, shape, protected)
        if thinner is None or set(thinner) <= protected - wanted:
            return None  # a list cut down to its names answers nothing the rows said
        keep = thinner


def _families(tables: Sequence[Table]) -> list[list[Table]]:
    """Tables with the same column names, in page order."""
    found: dict[tuple[frozenset[str], ...], list[Table]] = {}
    for table in tables:
        if len(_lines(table)) >= _MEMBER_ROWS and not table.pdf_page:
            key = tuple(_terms(c) for c in cells(table.headers[0]))
            found.setdefault(key, []).append(table)
    return list(found.values())


def complete_tables(chosen: Selection, page: Sequence[Block], query: str, limit: int) -> Selection:
    """The selection with each list it shows in part shown whole, when that fits."""
    excerpt = chosen.excerpt
    if not excerpt.matched or not any(b.kind == "table" for b in chosen.visible):
        return chosen
    q = Question.parse(query)
    if q.count is not None or dated_question(query):
        return chosen  # "top 10", "latest", one date: the rows asked for are already chosen
    visible = chosen.visible
    for group in _families(list(parse_tables(page))):
        shown = [_inside(t, visible) for t in group]
        rows = sum(len(_lines(t)) for t in group)
        if not any(shown) or rows < _MIN_ROWS or rows * _MIN_ROW_CHARS > limit:
            continue
        shape = _shape(group)
        if (
            not any(not s or _partial(t, s) for t, s in zip(group, shown, strict=True))
            or _by_name(group, shape, q)
            or not _terms(" ".join(q.words)) & _heading_terms(group)
        ):
            continue
        spans = [_span(t) for t in group]
        rest = tuple(b for b in visible if not any(lo <= b.start < hi for lo, hi in spans))
        if (added := _fit(group, shape, q, rest, limit)) is not None:
            visible = tuple(sorted((*rest, *added), key=lambda b: b.start))
    if visible == chosen.visible:
        return chosen
    text, words = assemble(visible)
    rows = sum(b.omitted_records for b in visible if b.kind == "table")
    return replace(
        chosen,
        visible=visible,
        excerpt=replace(excerpt, text=text, shown_words=words, omitted_rows=rows),
    )
