"""Every row of a table whose rows the question asks about as a group, not by name.

A question that counts, ranks or compares ("rivers longer than 500 km", "stations opened")
cannot be answered from the few rows a word match picked: one missing row changes the count.
When the selection shows only some rows of such a table and the whole table fits the budget
with its prose columns left out, the table is shown whole: the same rows in source order, the
columns that identify a row and carry its values, a line naming the columns left out.
Tables that share their column names under one page are one list (a table a year): they are
completed together. A list whose headings hold two of the question's words takes its room
from the other blocks, but not from a list the words fit as well or better. A list that
cannot fit gives all the rows of a category or year the question names (table_asked_part.py),
or keeps the rows it had.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass, replace

from hearth.answers.passages.blocks import Block, assemble
from hearth.answers.passages.excerpt import Selection
from hearth.answers.passages.latest_rows import dated_question
from hearth.answers.passages.list_requests import nouns
from hearth.answers.passages.table_asked_part import asked_values, carries, make_room
from hearth.answers.passages.table_blocks import IMAGE, LINK_TARGET, Table, all_tables
from hearth.answers.passages.table_shown import RULE, shown_blocks, shown_in_part, table_span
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
# A question about the set: a word of it that is also a row's name does not ask for one row.
_OF_THE_SET = re.compile(
    r"\b(?:all|every|each|list|how many|number of|counts?|total|most|least|fewest|highest|lowest"
    r"|largest|smallest|biggest|longest|shortest|oldest|rank(?:s|ed|ing)?)\b"
)
_OWN_WORDS = 2  # of the question's words in a list's headings before it may take others' room
_NUMBERS = re.compile(r"\d+")
_TITLE_WORD = re.compile(r"\w+")
_TITLE_WORDS = 3  # "Net income" as a heading may as well be a row or a subject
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
    short: frozenset[str]  # every term of a short cell in a column that names the rows
    rows: int  # data lines in all the tables
    name: int  # the first column of words: what the rows are called
    numbers: frozenset[str]  # the numbers the label column counts its rows by ("No." 1..25)


def _lines(table: Table) -> list[str]:
    """Every data line of the source table in page order, as the page wrote it."""
    return table.block.text.splitlines()[len(table.headers) :]


def _shape(tables: Sequence[Table], *, anywhere: bool = False) -> _Shape:
    names = tuple(_plain(c) for c in cells(tables[0].headers[0]))
    parsed = [cells(line) for table in tables for line in _lines(table)]
    stats, name = [], -1
    for j in range(len(names)):
        values = [_plain(p[j]) for p in parsed if j < len(p)]
        words = sum(1 for v in values if _LETTER.search(v))
        if name < 0 and words >= 0.6 * max(1, len(parsed)):
            name = j
        filled = sorted(len(v) for v in values if v)
        p90 = filled[int(0.9 * (len(filled) - 1))] if filled else 0
        stats.append((len(filled) / max(1, len(parsed)), p90))
    label = tables[0].label_column
    # In a list the question singles out, a word of some description ("Space agency") names
    # no row, except in a table of two columns, whose values are what its rows are about.
    # A bare number is a value; a number beside words ("Site 17") names the row.
    naming = range(len(names)) if anywhere or len(names) <= 2 else (label, max(name, 0))
    short = frozenset(
        term
        for p in parsed
        for j in naming
        if j < len(p) and len(value := _plain(p[j])) <= _SHORT and _LETTER.search(value)
        for term in _terms(value, numbers=True)
    )
    numbers = frozenset(
        digits
        for p in parsed
        if label < len(p) and (digits := _DIGITS.sub("", _plain(p[label]))) and digits.isdecimal()
    )
    return _Shape(names, tuple(stats), short, len(parsed), max(name, 0), numbers)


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


def _series(name: str) -> str:
    """A column's name with every number written alike.

    "Year ended 2023" and "Year ended 2021" are one measure over time. Dropping the widest
    showed only 2021 of an income statement's three years (recorded agent runs, 2026-12-23).
    """
    return " ".join(_NUMBERS.sub("#", name).split())


def _thinner(
    keep: tuple[int, ...], shape: _Shape, protected: frozenset[int]
) -> tuple[int, ...] | None:
    spare = [j for j in keep if j not in protected]
    if not spare:
        return None
    gone = max(spare, key=lambda j: shape.stats[j][1])
    name = shape.names[gone]
    if _NUMBERS.search(name) and any(
        j != gone and _series(shape.names[j]) == _series(name) for j in keep
    ):
        return None  # "2021" beside a dropped "2023" reads as the whole answer
    return tuple(j for j in keep if j != gone)


def _line(line: str, keep: Sequence[int]) -> str:
    row = cells(line)
    return "| " + " | ".join(_text(row[j]) if j < len(row) else "" for j in keep) + " |"


def _narrow(lines: Sequence[str], keep: Sequence[int]) -> list[str]:
    rule = "|" + " --- |" * len(keep)
    return [rule if all(RULE.fullmatch(c) for c in cells(x)) else _line(x, keep) for x in lines]


def _note(shape: _Shape, keep: Sequence[int], count: int, of: str) -> str:
    # A name the page repeats (one "Year" per season) is listed once: a caller can only name it.
    left = list(
        dict.fromkeys(
            shape.names[j] for j in range(len(shape.names)) if j not in keep and shape.names[j]
        )
    )
    text = f"All {count} rows{of} shown"
    if left:
        text += f"; columns left out: {', '.join(left)} (name one in the query to include it)"
    return f"[{text}.]"


def _whole(
    table: Table, rows: Sequence[str], keep: Sequence[int], note: str, elsewhere: int = 0
) -> Block:
    lines = _narrow([*table.headers, *rows], keep)
    text = "\n\n".join(filter(None, (table.caption, "\n".join(lines), note)))
    block, first = table.block, table.caption_start or table.block
    return replace(
        block,
        text=text,
        source=text,
        read_anchor=next(iter(rows), ""),
        start=first.start,
        word_start=first.word_start,
        words=word_count(text),
        source_end_word=block.word_start + block.words,
        omitted_records=len(_lines(table)) - len(rows) + elsewhere,
    )


@dataclass(frozen=True, slots=True)
class _List:
    """A list, or the part of it asked for: each table with the lines to show."""

    shape: _Shape
    parts: tuple[tuple[Table, tuple[str, ...]], ...]
    of: str = ""  # which rows they are, when not all of the list


def _blocks(found: _List, keep: Sequence[int]) -> tuple[Block, ...]:
    count = sum(len(rows) for _, rows in found.parts)
    note = _note(found.shape, keep, count, found.of)
    # Rows of the list's tables that are not among the parts are left out too.
    elsewhere = found.shape.rows - sum(len(_lines(table)) for table, _ in found.parts)
    last = len(found.parts) - 1
    return tuple(
        _whole(table, rows, keep, note if n == last else "", elsewhere if n == last else 0)
        for n, (table, rows) in enumerate(found.parts)
    )


def _fit(found: _List, q: Question, rest: Sequence[Block], limit: int) -> tuple[Block, ...] | None:
    shape = found.shape
    wanted = _wanted(shape, q)
    label = found.parts[0][0].label_column
    keep = _keep(label, shape, wanted)
    protected = wanted | {label, shape.name}
    if set(keep) <= protected - wanted:
        return None  # nothing but names: a grid of long cells is better read as the page has it
    floor = sorted(protected)
    if sum(len(x) + 1 for _, rows in found.parts for x in _narrow(rows, floor)) > limit:
        return None  # even the columns that must stay do not fit: no thinner list will
    while True:
        added = _blocks(found, keep)
        trial = tuple(sorted((*rest, *added), key=lambda b: b.start))
        if len(assemble(trial)[0]) <= limit:
            return added
        # The asked part of a list keeps its values: cut to its names it repeats the question.
        thinner = None if found.of else _thinner(keep, shape, protected)
        if thinner is None or set(thinner) <= protected - wanted:
            return None  # a list cut down to its names answers nothing the rows said
        keep = thinner


def _placed(
    found: _List, q: Question, rest: tuple[Block, ...], limit: int, stay: tuple[Block, ...] | None
) -> tuple[Block, ...] | None:
    """The page's blocks with the list among them.

    `stay` of None keeps every other block; otherwise the list may take their room, but
    never that of the blocks in `stay`.
    """
    if (added := _fit(found, q, rest, limit)) is None:
        if stay is None or (added := _fit(found, q, (), limit)) is None:
            return None
        rest = make_room(added, rest, stay, q.words, _terms, limit)
        if not set(stay) <= set(rest):
            return None
    return tuple(sorted((*rest, *added), key=lambda b: b.start))


def _asked_part(group: Sequence[Table], shape: _Shape, q: Question) -> _List | None:
    """The rows carrying the category or year values the question writes."""
    parsed = [[tuple(map(_plain, cells(line))) for line in _lines(t)] for t in group]
    every = [row for rows in parsed for row in rows]
    asked = asked_values(every, _terms(q.raw, numbers=True), _heading_terms(group), _number_terms)
    parts = tuple(
        (table, kept)
        for table, rows in zip(group, parsed, strict=True)
        if (kept := tuple(x for x, r in zip(_lines(table), rows, strict=True) if carries(r, asked)))
    )
    if not asked or not parts or sum(len(rows) for _, rows in parts) == shape.rows:
        return None
    named = ", ".join(value for j in sorted(asked) for value in sorted(asked[j]))
    return _List(shape, parts, f" with {named}")


def _number_terms(text: str) -> frozenset[str]:
    return _terms(text, numbers=True)


def _all_shown(found: _List, visible: Sequence[Block]) -> bool:
    text = "\n".join(b.text for b in visible)
    every = range(len(found.shape.names))
    return all(
        line in text or _line(line, every) in text for _, rows in found.parts for line in rows
    )


def _to_keep(
    group: Sequence[Table], lists: Sequence[Sequence[Table]], q: Question, visible: Sequence[Block]
) -> tuple[Block, ...] | None:
    """For a list the question's words mark out: the blocks that must stay beside it.

    They are the rows of lists the words fit as well. None when the list may take no room:
    fewer than two words, a list the words fit better, or a box of two columns (its
    headings name the page's subject) for a question that is not about the whole set.
    """
    asked = _terms(" ".join(q.words)) - _GENERIC

    def held(tables: Sequence[Table]) -> int:
        return len(asked & _heading_terms(tables))

    mine = held(group)
    boxed = len(cells(group[0].headers[0])) <= 2 and not _OF_THE_SET.search(q.raw)
    others = [g for g in lists if g[0] is not group[0] and any(shown_blocks(t, visible) for t in g)]
    if boxed or mine < _OWN_WORDS or any(held(g) > mine for g in others):
        return None
    return tuple(b for g in others if held(g) == mine for t in g for b in shown_blocks(t, visible))


def _writes_cell(tables: Sequence[Table], headings: frozenset[str], q: Question) -> bool:
    """Whether the question writes out a whole cell of several words ("Town 7"), in any column."""
    lines = (line for table in tables for line in _lines(table))
    return any(
        " " in value
        and len(value) <= _SHORT
        and value in q.raw
        and re.search(rf"(?<!\w){re.escape(value)}(?!\w)", q.raw)
        and not _terms(value, numbers=True) <= headings
        for line in lines
        for value in (_text(cell).lower() for cell in cells(line))
    )


def _completed(
    group: Sequence[Table],
    visible: tuple[Block, ...],
    q: Question,
    limit: int,
    stay: tuple[Block, ...] | None,
    *,
    titled: bool = False,
) -> tuple[Block, ...]:
    """The visible blocks with this list, or its asked part, shown in full."""
    shown = [shown_blocks(t, visible) for t in group]
    rows = sum(len(_lines(t)) for t in group)
    if not titled and (not any(shown) or rows < _MIN_ROWS):
        return visible
    shape = _shape(group, anywhere=stay is None)
    spans = [table_span(t) for t in group]
    rest = tuple(b for b in visible if not any(lo <= b.start < hi for lo, hi in spans))
    headings = _heading_terms(group)
    asked = _terms(" ".join(q.words))
    partial = any(not s or shown_in_part(t, s) for t, s in zip(group, shown, strict=True))
    named = _by_name(group, shape, q) or _writes_cell(group, headings, q)
    one_row = named and not titled and not _OF_THE_SET.search(q.raw)
    if rows * _MIN_ROW_CHARS <= limit and partial and not one_row and asked & headings:
        whole = _List(shape, tuple((t, tuple(_lines(t))) for t in group))
        if (placed := _placed(whole, q, rest, limit, stay)) is not None:
            return placed
    if (part := _asked_part(group, shape, q)) is None or _all_shown(part, visible):
        return visible
    return _placed(part, q, rest, limit, ()) or visible


def _titled(table: Table, q: Question) -> bool:
    """Whether the question writes out the table's own heading.

    "Consolidated statements of income, income from operations" names the statement and one
    of its lines. The line alone sent the caller back for the ones around it, with four
    fifths of the reply unused (recorded agent runs, 2026-12-23).
    """
    titles = [*(h.title for h in table.block.path[-1:]), *table.caption.split("\n\n")]
    asked = f" {' '.join(_TITLE_WORD.findall(q.raw.lower()))} "
    named = (_TITLE_WORD.findall(_text(t).lower()) for t in titles)
    return any(len(w) >= _TITLE_WORDS and f" {' '.join(w)} " in asked for w in named)


def _named_rows(table: Table, q: Question) -> tuple[str, ...]:
    """The rows whose whole label, of two words or more, the question writes out."""
    asked = f" {' '.join(_TITLE_WORD.findall(q.raw.lower()))} "

    def named(line: str) -> bool:
        row = cells(line)
        label = _text(row[table.label_column]) if table.label_column < len(row) else ""
        words = _TITLE_WORD.findall(label.lower())
        return len(words) > 1 and f" {' '.join(words)} " in asked

    return tuple(filter(named, _lines(table)))


def _rows_shown(table: Table, visible: Sequence[Block]) -> int:
    return sum(len(b.text.splitlines()) for b in shown_blocks(table, visible))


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
    if q.count is not None:
        return chosen  # "top 10": the rows asked for are already chosen
    dated = dated_question(query)
    visible = chosen.visible
    lists = _families(list(all_tables(tuple(page))))
    for group in lists:
        stay = _to_keep(group, lists, q, chosen.visible)
        # Tables with the same columns are one list, but a title singles out its own table.
        titled = [t for t in group if _titled(t, q)]
        for table in titled:
            visible = _completed([table], visible, q, limit, None, titled=True)
        if titled:
            # "Statements of comprehensive income, income from operations": the line stands
            # in another statement, so that one is shown too.
            for table in group:
                if table not in titled and _named_rows(table, q):
                    visible = _completed([table], visible, q, limit, None, titled=True)
            continue
        if dated:
            continue  # "latest", one date: the rows asked for are already chosen
        whole = _completed(group, visible, q, limit, stay)
        if whole == visible:  # not all of them fit: each that does, the fullest answer first
            for table in sorted(group, key=lambda t: -_rows_shown(t, visible)):
                whole = _completed([table], whole, q, limit, None)
        visible = whole
    if visible == chosen.visible:
        return chosen
    text, words = assemble(visible)
    rows = sum(b.omitted_records for b in visible if b.kind == "table")
    return replace(
        chosen,
        visible=visible,
        excerpt=replace(excerpt, text=text, shown_words=words, omitted_rows=rows),
    )
