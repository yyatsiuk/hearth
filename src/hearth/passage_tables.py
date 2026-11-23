"""Select source rows by their labels and the context that identifies their table."""

import re
from calendar import month_abbr, month_name
from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from itertools import chain

from hearth.passage_blocks import Block, assemble
from hearth.passage_forms import (
    filing_header,
    form_headings,
    is_fee_row,
    is_pdf_page,
    structured_prose,
)

_PIPE = re.compile(r"(?<!\\)\|")
_LINK = re.compile(r"\]\(https?://[^\s)]+\)")
_IMAGE = re.compile(r"\[\[Image: [^\]]*\]\](?:\([^)]*\))?")
_TOKEN = re.compile(r"\d{1,2}/\d{1,2}/\d{4}|[a-z]{1,2}-\d+[a-z]*|[^\W_]+", re.I)
_STOP = frozenset(
    ("a", "an", "the", "of", "for", "is", "are", "was", "were", "does", "do", "did", "how",
     "what", "which", "when", "at", "on", "in", "and", "by", "to", "with", "from", "as", "s",
     "show", "shows", "shown", "list", "lists", "listed", "use", "called", "table")
)  # fmt: skip
_ALIASES = {
    "ages": "age",
    "mo": "month",
    "mos": "month",
    "months": "month",
    "yr": "year",
    "yrs": "year",
    "years": "year",
    "fees": "fee",
    "rates": "rate",
    "vaccines": "vaccine",
    **{short.lower(): long.lower() for short, long in zip(month_abbr, month_name, strict=True)},
}
_DATE = re.compile(r"\d{1,2}/\d{1,2}/\d{4}")
_AGE = re.compile(r"\d+ (?:month|year)\b")
_VALUE = re.compile(r"^(?:[$+\u2212-]|\\-)?\s*[\d.,]+(?:\s*[%$])?$")
_ROW_ID = re.compile(r"(?:[a-z]{1,3}-?\d+[a-z]*|\d{1,2}/\d{1,2}/\d{4})")
_ACRONYM = re.compile(r"\(([A-Za-z0-9-]{2,8})[: ,)]")
_GFM_SEPARATOR = re.compile(r":?-+:?")
_MAX_HEADER_LINES = 4
_MAX_COHORT_ROWS = 12


def _published_date(value: str) -> date:
    try:
        return datetime.strptime(value, "%m/%d/%Y").date()
    except ValueError:
        return date.min


def _words(text: str) -> tuple[str, ...]:
    plain = _LINK.sub("]", text).lower().replace("<br>", " ")
    return tuple(_ALIASES.get(w, w) for w in _TOKEN.findall(plain) if w not in _STOP)


def _phrase(tokens: tuple[str, ...], query: str) -> bool:
    return bool(tokens and (" " + " ".join(tokens) + " ") in query)


def _cells(row: str) -> tuple[str, ...]:
    text = row.strip().removeprefix("|").removesuffix("|")
    return tuple(c.strip() for c in _PIPE.split(text))


def _line(row: Sequence[str]) -> str:
    return "| " + " | ".join(row) + " |"


@dataclass(frozen=True, slots=True)
class Row:
    label: str
    lines: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Table:
    block: Block
    caption: str
    headers: tuple[str, ...]
    rows: tuple[Row, ...]
    label_column: int
    note: str
    column_note: str
    pdf_page: str

    def render(self, rows: Sequence[Row], column: int | None) -> Block:
        lines = (*self.headers, *(line for row in rows for line in row.lines))
        if column is not None:
            lines = tuple(
                _IMAGE.sub("", _project(line, self.label_column, column)) for line in lines
            )
        note = self.note if any(r"\-" in line for row in rows for line in row.lines) else ""
        if column is not None:
            note = self.column_note or note
        text = "\n\n".join(filter(None, (self.pdf_page, self.caption, "\n".join(lines), note)))
        block = (
            form_headings(self.block, [row.label for row in rows]) if self.pdf_page else self.block
        )
        return replace(block, text=text, source=text, words=len(text.split()))


def _project(line: str, label: int, column: int) -> str:
    row = _cells(line)
    return _line([row[i] if i < len(row) else "" for i in sorted({label, column})])


def _header_end(rows: Sequence[tuple[str, ...]]) -> int:
    top = rows[0]
    count = 2
    for cells in rows[2 : 2 + _MAX_HEADER_LINES]:
        if len(cells) != len(top) or not any(cells):
            break
        # Government spreadsheets and financial statements commonly place dates
        # under a group of column names after the GFM separator.
        if cells[0] and not (
            cells[0] == top[0]
            or (sum(map(bool, top)) == 1 and not any(_VALUE.match(cell) for cell in cells[1:]))
        ):
            break
        count += 1
        top = cells
    return count


def _data_rows(
    lines: Sequence[str], cells: Sequence[tuple[str, ...]], label: int
) -> tuple[Row, ...]:
    rows: list[Row] = []
    for line, parts in zip(lines, cells, strict=True):
        key = parts[label] if label < len(parts) else ""
        # An index can repeat the name of the requested table. Its cells point
        # elsewhere in the same document and do not contain that table's values.
        if rows and (key == rows[-1].label or not key) and any(parts) and len(rows[-1].lines) < 4:
            last = rows[-1]
            rows[-1] = Row(last.label, (*last.lines, line))
        elif key and not all(
            not cell or (cell.startswith("[") and "#" in cell.partition("](")[2]) for cell in parts
        ):
            rows.append(Row(key, (line,)))
    return tuple(rows)


def _caption(page: Sequence[Block], i: int) -> str:
    lines = []
    block = page[i]
    for previous in reversed(page[max(0, i - 2) : i]):
        text = previous.text
        if (
            previous.path != block.path
            or previous.kind != "prose"
            or not text
            or len(text) > 130
            or "\n" in text
            or text.startswith(("<!--", "[", "-", "!", "$"))
            or text.endswith((".", "?", "!"))
        ):
            break
        lines.append(text)
    return "\n\n".join(reversed(lines))


def _missing_note(block: Block) -> str:
    if block.kind != "code" or not block.text.startswith("```\n"):
        return ""
    # The BLS release explains its dash values immediately above the table.
    for paragraph in reversed(block.text.split("\n\n")):
        flat = " ".join(paragraph.split())
        if "did not collect" in flat and "data" in flat:
            return flat.split(" ----", 1)[0][:700].rstrip()
    return ""


def _tables(page: Sequence[Block]) -> Iterator[Table]:
    pdf_labels: tuple[str, ...] = ()
    pdf_page = ""
    for i, block in enumerate(page):
        if is_pdf_page(block.text):
            pdf_page, pdf_labels = block.text, ()
        elif pdf_page and (labels := filing_header(block.text)):
            pdf_labels = labels
        if block.kind != "table":
            continue
        lines = block.text.splitlines()
        if len(lines) < 3:
            continue
        cells = tuple(map(_cells, lines))
        if not all(_GFM_SEPARATOR.fullmatch(c) for c in cells[1]):
            continue
        end = _header_end(cells)
        headers = tuple(lines[:end])
        body, values = lines[end:], cells[end:]
        if len(cells[0]) == len(pdf_labels) and is_fee_row(cells[0][0], cells[0][-1]):
            # A ruled PDF fragment can start with a data row. Keep that row and
            # the explicit column labels extracted earlier on the same page.
            headers = (_line(pdf_labels), lines[1])
            body, values = [lines[0], *lines[2:]], (cells[0], *cells[2:])
        # Timetables may put a numeric fare zone before the station's actual label.
        label = next((j for j, name in enumerate(cells[0][:2]) if " name" in name.lower()), 0)
        rows = _data_rows(body, values, label)
        if rows:
            prior = page[i - 1] if i else None
            # An age column can depend on the schedule's notes even when it
            # names a dose directly (e.g. the CDC schedule's prefatory warning).
            column_note = (
                prior.text
                if prior
                and prior.path == block.path
                and len(prior.text) < 500
                and "must be read with" in prior.text.lower()
                else ""
            )
            yield Table(
                block,
                _caption(page, i),
                headers,
                rows,
                label,
                _missing_note(prior) if prior else "",
                column_note,
                pdf_page,
            )


@dataclass(frozen=True, slots=True)
class Question:
    words: frozenset[str]
    phrase: str

    @classmethod
    def parse(cls, query: str) -> "Question":
        words = _words(query)
        return cls(frozenset(words), " " + " ".join(words) + " ")


def _column(table: Table, q: Question) -> tuple[int | None, int]:
    matches: dict[int, int] = {}
    for row in (table.headers[0], *table.headers[2:]):
        for i, cell in enumerate(_cells(row)):
            words = _words(cell)
            if i != table.label_column and _phrase(words, q.phrase):
                matches[i] = max(matches.get(i, 0), len(set(words)))
    if not matches:
        return None, 0
    best = max(matches.values())
    columns = [i for i, score in matches.items() if score == best]
    return (columns[0], best) if len(columns) == 1 else (None, 0)


@dataclass(frozen=True, slots=True)
class Match:
    score: float
    label: frozenset[str]
    exact: bool
    block: Block | None = None
    table: Table | None = None
    row: Row | None = None
    column: int | None = None


def _label_match(label: str, q: Question) -> tuple[float, frozenset[str], bool]:
    label = _IMAGE.sub("", label)
    words = _words(label)
    if not words:
        return 0, frozenset(), False
    terms = frozenset(words)
    shared = q.words & terms
    exact = _phrase(words, q.phrase)
    first = words[0]
    if _DATE.fullmatch(first) and (day := _published_date(first)) != date.min:
        spelled = (month_name[day.month].lower(), str(day.day), str(day.year))
        if _phrase(spelled, q.phrase):
            return 14.5, frozenset(spelled), True
    if first in q.words and (
        _ROW_ID.fullmatch(first) or (len(words) == 1 and len(first) > 1 and first.isdecimal())
    ):
        # Form and date identifiers distinguish the subject from conditions that cite it.
        return 14 + len(shared) / 2, frozenset({first}), True
    short = _words(label.split("<br>", 1)[0].split(" (", 1)[0])
    if exact or _phrase(short, q.phrase):
        matched = terms if exact else frozenset(short)
        return 8 + min(5, len(matched)), matched, True
    if len(shared) >= 2 and len(shared) >= len(terms) * 0.45:
        return 3 + len(shared) + len(shared) / len(terms), shared, False
    # A named acronym in a long human-readable label can be the requested row.
    acronym = next(
        (
            t.lower()
            for t in _ACRONYM.findall(label)
            if t.lower() in shared and sum(ch.isupper() or ch.isdigit() for ch in t) >= 2
        ),
        "",
    )
    return (8, frozenset({acronym}), True) if acronym else (0, frozenset(), False)


def _table_matches(table: Table, q: Question) -> Iterator[Match]:
    column, column_score = _column(table, q)
    headings = [h.title for h in table.block.path]
    owners = [*headings[-1:], *table.caption.split("\n\n")]
    context = set(_words(" ".join([*headings, table.caption])))
    score = min(6, len(context & q.words)) * 0.8 + column_score
    owner_match = any(
        len(words := _words(name)) >= 2 and _phrase(words, q.phrase) for name in owners
    )
    score += 3 if owner_match else 0
    headers = _cells(table.headers[0])
    age = column is not None and _AGE.fullmatch(" ".join(_words(headers[column])))
    project = column if age or len(headers) > 20 else None
    labels = []
    for row in table.rows:
        strength, terms, exact = _label_match(row.label, q)
        if strength:
            labels.append(
                Match(strength + score, terms, exact, table=table, row=row, column=project)
            )
    if labels:
        yield from labels
    elif column is not None:
        if "latest" in q.words and all(_DATE.fullmatch(r.label) for r in table.rows):
            row = max(table.rows, key=lambda r: _published_date(r.label))
            if _published_date(row.label) != date.min:
                yield Match(10 + score, frozenset({row.label}), True, table=table, row=row)
        elif age:
            yield Match(9 + score, frozenset(), True, table=table, column=column)
    elif owner_match and len(table.rows) <= _MAX_COHORT_ROWS:
        yield Match(8 + score, frozenset(), True, table=table)


def _render_matches(matches: Sequence[Match]) -> Iterator[Block]:
    tables: dict[tuple[Table, int | None], list[Row]] = defaultdict(list)
    for match in matches:
        if match.table:
            key = (match.table, match.column)
            if match.row:
                tables[key].append(match.row)
            elif match.column is not None:
                tables[key] = [
                    r
                    for r in match.table.rows
                    if any(
                        match.column < len(cells) and cells[match.column]
                        for cells in map(_cells, r.lines)
                    )
                ]
            else:
                tables[key] = list(match.table.rows)
        elif match.block:
            yield match.block
    for (table, column), rows in tables.items():
        yield table.render(tuple(row for row in table.rows if row in rows), column)


def focus(page: tuple[Block, ...], query: str, limit: int) -> tuple[Block, ...]:
    """Prefer a bounded, citable extract when a question identifies a structured answer."""
    q = Question.parse(query)
    if not q.words:
        return ()
    candidates = chain.from_iterable(_table_matches(table, q) for table in _tables(page))
    forms = (
        Match(
            score + bonus, terms or (q.words & set(_words(label))), exact or bonus >= 9, block=block
        )
        for label, block, bonus in structured_prose(page, q.words)
        for score, terms, exact in (_label_match(label, q),)
        if score or bonus >= 9
    )
    ranked = sorted(chain(candidates, forms), key=lambda m: -m.score)
    if not ranked:
        return ()
    best = ranked[0]
    if not best.exact and best.score < 9:
        return ()
    # A second requested label is an independent answer. A repetition of the first
    # label in another table, or a longer row just mentioning it, is not.
    selected = [best]
    covered = set(best.label)
    for match in ranked[1:]:
        if (
            not best.label
            or not match.exact
            or not match.label
            or match.label & covered
            or match.score < best.score * 0.70
        ):
            continue
        selected.append(match)
        covered.update(match.label)
    visible = tuple(sorted(_render_matches(selected), key=lambda b: b.start))
    return visible if visible and len(assemble(visible)[0]) <= limit else ()


def row_priority(block: Block, q: Question) -> float:
    """Use row-label evidence in a multi-source reply without discarding other sources."""
    if block.kind != "table" or not block.path or not block.path[-1].table:
        return 1.0
    cells = _cells(block.text)
    label = next((cell for cell in cells if cell), "")
    score, terms, exact = _label_match(label, q)
    # One ordinary word in an infobox (for example "Children") carries too
    # little evidence to take room from another source in the same reply.
    return 1.6 if exact and (len(terms) >= 2 or score >= 14) else 1.0
