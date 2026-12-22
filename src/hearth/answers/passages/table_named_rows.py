"""The rows a question names by a key they hold: a version, date, code, amount or name.

A table's keys sit in its label column and in any column that repeats almost no value. A
key is named when the question writes the whole of it: "4.1.1" is not written by "4.1.11",
and where a longer and a shorter key overlap, the longer one is meant. What else the row
says plays no part. On a release table, naming three versions showed two: the third's
digits were all among another's, and the reply only counted the rows it left out.
"""

import re
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from hearth.answers.passages.row_dates import cell_date, full_dates
from hearth.answers.passages.table_blocks import IMAGE, Table
from hearth.answers.passages.table_headers import NUMBER_CELL
from hearth.answers.passages.tables import US_SPELLINGS
from hearth.output.sections import strip_links
from hearth.text.markdown_cells import cells
from hearth.text.match_text import compatible

type At = tuple[int, int]  # a table's position on the page, a row's position in it

_MARKS = re.compile(r"\*\*|[*`\[\]]|\\(?=[^\w\s])")
_FOOTNOTES = re.compile(r"(?:\s*(?:\[[^\[\]]{1,4}\]|\(\d{1,2}\)|[*†‡§]))+$")
_V = re.compile(r"(?<![^\W_])v(?=\d+\.\d)", re.I)
_ASIDE = re.compile(r"\s*\([^()]*\)$")
_DIGIT_LETTER = re.compile(r"(?<=\d) ?(?=[^\W\d_])")
# What plain_cell changes in an ASCII cell; most cells of a long table hold none of it.
_MARKED = re.compile(r"[\[\]<*`\\(]|v\d|u\.s\.|united states of", re.I)
# A letter or digit that glues to its neighbours. Scripts written without spaces do not.
_GLUE = r"[^\W_\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\uf900-\ufaff]"
_LEFT = rf"(?<!{_GLUE})(?<!{_GLUE}[.\-_/:])"
_RIGHT = rf"(?!{_GLUE})(?![.\-_/:]{_GLUE})"
_TOKEN = re.compile(rf"{_GLUE}+(?:[.\-_/:]{_GLUE}+)*")
_VERSION = re.compile(r"\d+(?:\.\d+){2,}[a-z]?", re.I)
_FAMILY = re.compile(rf"{_LEFT}\d+(?:\.\d+)+{_RIGHT}")  # "2.14", with rows "2.14.0"...
_QUANTITY = re.compile(r"[$€£]?\s?\d[\d,]*(?:\.\d+)?\s?(?:%|[^\W\d_]{1,4})?")
_EXCLUDED = re.compile(
    r"\b(?:except|excluding|besides|without|other than|but not)\s+(?:[^\W\d_]+\s+)?$", re.I
)
_COMPARED = re.compile(r"(?:\b(?:than|over|under|above|below|least|most|up to)\s+|[<>≤≥=]\s?)$")
_BOUNDED = re.compile(r"\b(?:after|before|since|until|by|from|to|between|and)\s+$", re.I)
_NUMBERED = re.compile(r"(?:#|\bno\.?|\bnumber)\s*$", re.I)
_SEPARATOR = re.compile(
    r"\s*(?:(?:,|;|/|&|\+|\u3001|\uff0c)\s*)?(?:(?:and|or|vs\.?|versus|und|oder|et|ou|y|e)\s+|和|与|及|と)?"
)
_LISTED = re.compile(r"[,;/&+\u3001\uff0c和与及と]|\b(?:and|or|vs|versus|und|oder|et|ou|y|e)\b")
_MIN_DISTINCT = 0.9  # a column this distinct identifies its rows
_MAX_SAME = 4  # a value on more rows than this is a group, not a key
_LONGEST = 60  # longer cells are prose


@dataclass(frozen=True, slots=True)
class Named:
    keys: tuple[tuple[str, tuple[At, ...]], ...] = ()  # as the question writes them, in order
    unheld: tuple[str, ...] = ()  # written like a table's keys, on no row


@dataclass(frozen=True, slots=True)
class _Span:
    start: int
    end: int
    key: str


def plain_cell(cell: str) -> str:
    """A cell or a question as a reader compares it: no links, marks or footnotes."""
    if cell.isascii() and not _MARKED.search(cell):
        return " ".join(cell.split())
    text = strip_links(IMAGE.sub("", compatible(cell).split("<br>", 1)[0]))
    text = US_SPELLINGS.sub("United States", text)
    return " ".join(_V.sub("", _MARKS.sub("", _FOOTNOTES.sub("", text.strip()))).split())


def _key_columns(table: Table, lines: Sequence[tuple[str, ...]]) -> Iterator[int]:
    yield table.label_column
    for j in range(max(map(len, lines), default=0)):
        values = [line[j] for line in lines if j < len(line) and line[j]]
        distinct = len(set(values)) >= _MIN_DISTINCT * len(values)
        if j != table.label_column and len(values) >= 2 and distinct:
            yield j


def _keyable(value: str, label: bool) -> bool:
    if not 2 <= len(value) <= _LONGEST or not any(c.isalnum() for c in value):
        return False
    # Outside the label column, amounts and bare numbers are values, not names.
    amount = "$" in value or "%" in value or bool(NUMBER_CELL.fullmatch(value))
    return label or not amount or bool(_VERSION.fullmatch(value))


def _table_keys(table: Table) -> dict[str, tuple[int, ...]]:
    """Every key of one table, lower-cased, with the rows that hold it."""
    lines = [tuple(map(plain_cell, cells(row.lines[0]))) if row.lines else () for row in table.rows]
    labels = [plain_cell(row.label) for row in table.rows]
    found: dict[str, tuple[int, ...]] = {}
    for j in _key_columns(table, lines):
        column: dict[str, tuple[int, ...]] = {}
        label = j == table.label_column
        for i, line in enumerate(lines):
            value = labels[i] if label else (line[j] if j < len(line) else "")
            if _keyable(value, label):
                for form in {value.casefold(), _ASIDE.sub("", value).casefold()}:
                    column[form] = (*column.get(form, ()), i)
        for key, rows in column.items():
            # The label column is read first: a key there is not also a mention elsewhere.
            if len(key) >= 2 and len(rows) <= _MAX_SAME and key not in found:
                found[key] = rows
    return found


def _written(key: str, text: str) -> Iterator[tuple[int, int]]:
    # "64GB" and "64 GB" are one amount.
    pattern = r"\s?".join(map(re.escape, _DIGIT_LETTER.split(key)))
    for match in re.finditer(_LEFT + pattern + _RIGHT, text, re.I):
        yield match.start(), match.end()


def _spans(keys: Sequence[str], text: str) -> tuple[_Span, ...]:
    """Where the question writes a key; of two that overlap, the longer one."""
    squeezed = text.casefold().replace(" ", "")
    found = [
        _Span(start, end, key)
        for key in keys
        if key.replace(" ", "") in squeezed
        for start, end in _written(key, text)
    ]
    # A version with no row of its own names its family's rows, as "1.20" covers "1.20.3".
    for match in _FAMILY.finditer(text):
        if match[0] not in keys and any(key.startswith(match[0] + ".") for key in keys):
            found.append(_Span(match.start(), match.end(), match[0]))
    dates = full_dates(text)
    for key in keys:
        if dates and (day := cell_date(key)) and day[2]:
            found.extend(_Span(start, end, key) for start, end, when in dates if when == day)
    kept: list[_Span] = []
    for span in sorted(found, key=lambda s: (s.start - s.end, s.start)):
        if all(span.end <= k.start or span.start >= k.end or span.key == k.key for k in kept):
            kept.append(span)
    return tuple(sorted(kept, key=lambda s: s.start))


def _rows_of(index: dict[str, tuple[int, ...]], key: str) -> tuple[int, ...]:
    if key in index or not _FAMILY.fullmatch(key):
        return index.get(key, ())
    family = (rows for held, rows in index.items() if held.startswith(key + "."))
    return tuple(sorted({i for rows in family for i in rows}))


def _listed(span: _Span, spans: Sequence[_Span], text: str) -> bool:
    for other in spans:
        if other.key != span.key:
            left, right = sorted((span, other), key=lambda s: s.start)
            gap = text[left.end : right.start]
            if _SEPARATOR.fullmatch(gap) and _LISTED.search(gap):
                return True
    return False


def _meant(span: _Span, spans: Sequence[_Span], text: str, headers: frozenset[str]) -> bool:
    """Whether this mention asks for the row, not for a word, a bound or an exception."""
    before = text[: span.start]
    if _EXCLUDED.search(before):
        return False
    written = text[span.start : span.end]
    if not any(c.isdigit() for c in span.key):
        # An ordinary word names a row only when written as a name or listed with a key.
        named = written[0].isupper() and span.start > 0
        uncased = not written[0].islower() and not written[0].isupper()
        quoted = before.endswith(('"', "“", "'"))
        return span.key not in headers and (
            named or uncased or quoted or _listed(span, spans, text)
        )
    if _QUANTITY.fullmatch(span.key) and _COMPARED.search(before):
        return False
    if span.key.isdecimal() and len(span.key) < 3:
        words = before.casefold().split()
        return bool(_NUMBERED.search(before) or (words and words[-1] in headers))
    return True


def _shape(value: str) -> str:
    return re.sub(r"\d+", "9", value.casefold())


def _unheld(tables: Sequence[Table], text: str, spans: Sequence[_Span]) -> Iterator[str]:
    """Words shaped like most of a label column's keys that no row holds."""
    shapes: set[str] = set()
    dated = False
    for table in tables:
        labels = [v for row in table.rows if (v := plain_cell(row.label))]
        if len(labels) < 3:
            continue
        dated |= 2 * sum(bool((d := cell_date(v)) and d[2]) for v in labels) > len(labels)
        counts = Counter(map(_shape, labels))
        shapes |= {s for s, n in counts.items() if 2 * n > len(labels) and "9" in s and s != "9"}

    def free(start: int, end: int) -> bool:
        before = text[:start]
        return all(end <= s.start or start >= s.end for s in spans) and not (
            _EXCLUDED.search(before) or _COMPARED.search(before)
        )

    for match in _TOKEN.finditer(text):
        if _shape(match[0]) in shapes and free(*match.span()):
            yield match[0]
    for start, end, _ in full_dates(text):
        if dated and free(start, end) and not _BOUNDED.search(text[:start]):
            yield text[start:end]


def may_name(query: str) -> bool:
    """Whether a question holds anything a key could be: a number, a name or a list."""
    text = plain_cell(query)
    return bool(
        any(c.isdigit() for c in text)
        or any(c.isupper() for c in text[1:])
        or any(c.isalpha() and not c.islower() and not c.isupper() for c in text)
        or _LISTED.search(text)
        or '"' in text
        or "“" in text
    )


def find_named(tables: Sequence[Table], query: str) -> Named:
    """The keys the question writes and the rows that hold them, in the question's order."""
    text = plain_cell(query)
    indexes = [_table_keys(table) for table in tables]
    spans = _spans(tuple(dict.fromkeys(k for index in indexes for k in index)), text)
    headers = frozenset(
        plain_cell(value).casefold()
        for table in tables
        for value in (*cells(table.headers[0]), *(h.title for h in table.block.path))
    )
    keys: dict[str, tuple[At, ...]] = {}
    for span in spans:
        if _meant(span, spans, text, headers):
            written = text[span.start : span.end]
            keys[written] = tuple(
                (t, row) for t, index in enumerate(indexes) for row in _rows_of(index, span.key)
            )
    unheld = tuple(dict.fromkeys(_unheld(tables, text, spans)))
    return Named(tuple(keys.items()), unheld)
