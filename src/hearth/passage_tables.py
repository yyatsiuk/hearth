"""Select source rows by their labels and the context that identifies their table."""

import re
from calendar import month_abbr, month_name
from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from itertools import chain

from hearth.engine.pdf_statement_headers import DATE as _PERIOD_DATE
from hearth.engine.pdf_statement_headers import DAY as _PERIOD_DAY
from hearth.engine.pdf_statement_headers import QUALIFIER as _PERIOD_QUALIFIER
from hearth.passage_blocks import Block, assemble
from hearth.passage_facts import diagram_facts, numeric_records, plan_cards
from hearth.passage_forms import structured_prose
from hearth.passage_records import field_pairs, footnoted_fields, headed_prices, priced_list
from hearth.passage_table_blocks import (
    IMAGE,
    LINK_TARGET,
    NUMBER_CELL,
    SUBHEADING,
    Row,
    Table,
    cells,
    parse_tables,
    uniform_cells,
)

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
    "fares": "fare",
    "rates": "rate",
    "boxes": "box",
    "vaccines": "vaccine",
    **{short.lower(): long.lower() for short, long in zip(month_abbr, month_name, strict=True)},
}
_DATE = re.compile(r"\d{1,2}/\d{1,2}/\d{4}")
_AGE = re.compile(r"\d+ (?:month|year)\b")
_ROW_ID = re.compile(r"(?:[a-z]{1,3}-?\d+[a-z]*|\d{1,2}/\d{1,2}/\d{4})")
_ACRONYM = re.compile(r"\(([A-Za-z0-9-]{2,8})[: ,)]")
_TIME = re.compile(r"\b\d{1,2}:\d{2}(?:[ap]m?)?\b", re.I)
_QUALIFIER = re.compile(r"^[a-z]\.\s", re.I)
_CODE_LIST = re.compile(r"^\d{3,}(?:/\d{3,})+$")
_MAX_COHORT_ROWS = 12
_PERIOD_YEARS = re.compile(r"(?:19|20)\d{2}(?:\s+(?:19|20)\d{2})*")
_YEAR_FIRST = re.compile(rf"(?:19|20)\d{{2}}\s+{_PERIOD_DAY.pattern}", re.I)


def _published_date(value: str) -> date:
    try:
        return datetime.strptime(value, "%m/%d/%Y").date()
    except ValueError:
        return date.min


def _words(text: str) -> tuple[str, ...]:
    plain = LINK_TARGET.sub("]", text).lower().replace("<br>", " ")
    return tuple(_ALIASES.get(w, w) for w in _TOKEN.findall(plain) if w not in _STOP)


def _phrase(tokens: tuple[str, ...], query: str) -> bool:
    return bool(tokens and (" " + " ".join(tokens) + " ") in query)


@dataclass(frozen=True, slots=True)
class Question:
    words: frozenset[str]
    phrase: str
    raw: str

    @classmethod
    def parse(cls, query: str) -> "Question":
        words = _words(query)
        return cls(frozenset(words), " " + " ".join(words) + " ", query.lower())


def _column(table: Table, q: Question) -> tuple[int | None, int]:
    matches: dict[int, int] = {}
    for row in (table.headers[0], *table.headers[2:]):
        for i, cell in enumerate(cells(row)):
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
    neighbors: bool = False


def _label_match(label: str, q: Question) -> tuple[float, frozenset[str], bool]:
    label = IMAGE.sub("", label)
    # A dotted prefix can distinguish destinations that otherwise have the same name.
    words = _words(label)
    if not words or (
        (m := _QUALIFIER.match(label)) and m[0][0].lower() in _STOP and m[0].lower() not in q.raw
    ):
        return 0, frozenset(), False
    terms = frozenset(words)
    shared = q.words & terms
    exact = _phrase(words, q.phrase)
    first = words[0]
    if _DATE.fullmatch(first) and (day := _published_date(first)) != date.min:
        spelled = (month_name[day.month].lower(), str(day.day), str(day.year))
        if _phrase(spelled, q.phrase):
            return 14.5, frozenset(spelled), True
    ids = frozenset(label.split("/")) if _CODE_LIST.fullmatch(label) else frozenset({first})
    if ids & q.words and (
        len(ids) > 1
        or _ROW_ID.fullmatch(first)
        or (len(words) == 1 and len(first) > 1 and first.isdecimal())
    ):
        # Form and date identifiers distinguish the subject from conditions that cite it.
        return 14 + len(shared) / 2, ids & q.words, True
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


def _latest_dated(tables: Sequence[Table], q: Question) -> Iterator[Match]:
    if not q.words & {"latest", "current"}:
        return
    rows = []
    for table in tables:
        owner = table.date_owner
        if owner is None or _words(cells(table.headers[0])[0]) != ("date",):
            continue
        terms = q.words.intersection(_words(owner.title))
        if len(terms) < 2:
            continue
        year = table.block.path[-1]
        for row in table.rows:
            label = _words(row.label)
            if len(label) != 2:
                continue
            try:
                when = datetime.strptime(f"{label[0]} {label[1]} {year.title}", "%B %d %Y").date()
            except ValueError:
                continue
            rows.append((len(terms), when, table, row, terms))
    if rows:
        _, _, table, row, terms = max(rows, key=lambda item: item[:2])
        owner = table.date_owner
        assert owner is not None
        path = (*table.block.path[:-1], owner, table.block.path[-1])
        table = replace(table, block=replace(table.block, path=path))
        yield Match(11 + len(terms), terms, True, table=table, row=row)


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
    headers = cells(table.headers[0])
    age = column is not None and _AGE.fullmatch(" ".join(_words(headers[column])))
    project = column if age or len(headers) > 20 else None
    labels = []
    for row in table.rows:
        strength, terms, exact = _label_match(row.label, q)
        if "$" in row.label and NUMBER_CELL.match(row.label.split("$")[-1].strip()):
            # A flattened label/price cell still has a label before the currency.
            price_terms = frozenset(_words(row.label.split("$", 1)[0]))
            if price_terms and price_terms <= q.words:
                strength, terms, exact = 8 + len(price_terms), price_terms, True
        if (
            not strength
            and row.group
            and SUBHEADING.match(cells(row.group)[0])
            and any(re.search(r"\d", LINK_TARGET.sub("", line)) for line in row.lines)
        ):
            # A mirrored heading identifies the field even in a one-word facet query.
            terms = q.words.intersection(_words(row.label))
            if terms:
                strength, exact = 8 + len(terms), True
        if strength:
            if row.group:
                strength += 0.7 * len(q.words.intersection(_words(row.group)))
            labels.append(
                Match(
                    strength + score,
                    terms,
                    exact,
                    table=table,
                    row=row,
                    column=project,
                    neighbors=project is None
                    and bool({"train", "trains"} & q.words)
                    and len(_TIME.findall(row.lines[0])) >= 2,
                )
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
    elif owner_match and (
        len(table.rows) <= _MAX_COHORT_ROWS
        or (uniform_cells(headers) and any(row.group for row in table.rows))
    ):
        yield Match(8 + score, frozenset(), True, table=table)


def _render_matches(
    matches: Sequence[Match], *, include_neighbors: bool = False
) -> Iterator[Block]:
    tables: dict[tuple[Table, int | None], list[Row]] = defaultdict(list)
    for match in matches:
        if match.table:
            key = (match.table, match.column)
            if match.row:
                tables[key].append(match.row)
                if include_neighbors and match.neighbors:
                    i = match.table.rows.index(match.row)
                    tables[key].extend(match.table.rows[max(0, i - 1) : i + 2])
            elif match.column is not None:
                tables[key] = [
                    r
                    for r in match.table.rows
                    if any(
                        match.column < len(cells) and cells[match.column]
                        for cells in map(cells, r.lines)
                    )
                ]
            else:
                tables[key] = list(match.table.rows)
        elif match.block:
            yield match.block
    for (table, column), rows in tables.items():
        yield table.render(tuple(row for row in table.rows if row in rows), column)


def _field_pairs_with_values(
    page: Sequence[Block], query: frozenset[str]
) -> Iterator[tuple[str, Block, float]]:
    for label, block, bonus in field_pairs(page, query):
        # Flattened PDF headings can alternate just like label/value pairs.
        lines = [line.strip() for line in block.text.splitlines() if line.strip()]
        if any(_PERIOD_QUALIFIER.fullmatch(line) for line in lines) and all(
            any(
                pattern.fullmatch(line)
                for pattern in (
                    _PERIOD_QUALIFIER,
                    _PERIOD_DATE,
                    _PERIOD_DAY,
                    _PERIOD_YEARS,
                    _YEAR_FIRST,
                )
            )
            for line in lines
        ):
            continue
        yield label, block, bonus


def _focus_rows(page: tuple[Block, ...], query: str, limit: int) -> tuple[Block, ...]:
    """Prefer a bounded, citable extract when a question identifies a structured answer."""
    q = Question.parse(query)
    if not q.words:
        return ()
    tables = tuple(parse_tables(page))
    candidates = chain(
        _latest_dated(tables, q), chain.from_iterable(_table_matches(table, q) for table in tables)
    )
    forms = (
        Match(
            score + bonus, terms or (q.words & set(_words(label))), exact or bonus >= 9, block=block
        )
        for label, block, bonus in chain(
            structured_prose(page, q.words),
            _field_pairs_with_values(page, q.words),
            footnoted_fields(page, q.words),
            headed_prices(page, q.words),
        )
        for score, terms, exact in (_label_match(label, q),)
        if score or bonus >= 9
    )
    ranked = sorted(chain(candidates, forms), key=lambda m: -m.score)
    if not ranked:
        priced = priced_list(page, query, q.words, limit)
        return (priced,) if priced else ()
    best = ranked[0]
    if (
        best.table
        and best.row is None
        and best.column is None
        and (len(best.table.rows) > _MAX_COHORT_ROWS)
    ):
        links = bool(q.words & {"book", "buy", "link", "links", "url", "urls"})
        return _fit_cohort(best.table, limit, compact=not links)
    if not best.exact and best.score < 9:
        return ()
    # A second requested label is an independent answer. A repetition of the first
    # label in another table, or a longer row just mentioning it, is not.
    return _fit_matches(ranked, limit)


def focus(page: tuple[Block, ...], query: str, limit: int) -> tuple[Block, ...]:
    q = Question.parse(query)
    if focused := diagram_facts(page, q.phrase, limit) or plan_cards(page, query, limit):
        return focused
    if focused := _focus_rows(page, query, limit):
        return focused
    facts = []
    for raw_label, block in numeric_records(page):
        # Match common short labels against their expanded form in a metric tile.
        label = (
            re.sub(r"\bcapitalization\b", "cap", raw_label, flags=re.I)
            if "cap" in q.words
            else raw_label
        )
        score, terms, exact = _label_match(label, q)
        if exact:
            facts.append(Match(score, terms, exact, block=block))
    covered = frozenset().union(*(f.label for f in facts))
    if facts and not (q.words - covered - {"current", "latest", "value", "values"}):
        return _fit_matches(sorted(facts, key=lambda f: -f.score), limit)
    return ()


def _fit_matches(ranked: Sequence[Match], limit: int) -> tuple[Block, ...]:
    def render(matches: Sequence[Match], *, neighbors: bool = False) -> tuple[Block, ...]:
        return tuple(
            sorted(
                _render_matches(matches, include_neighbors=neighbors),
                key=lambda b: b.start,
            )
        )

    best = ranked[0]
    selected = [best]
    visible = render(selected)
    if len(assemble(visible)[0]) > limit:
        if best.table and best.row is None and best.column is None:
            return _fit_cohort(best.table, limit)
        return ()
    covered = set(best.label)
    for match in ranked[1:]:
        if (
            not best.label
            or not match.exact
            or not match.label
            or not (match.label - covered)
            or (match.label & covered and (match.table is None or match.table != best.table))
            or match.score < best.score * 0.70
        ):
            continue
        trial = render([*selected, match])
        if len(assemble(trial)[0]) <= limit:
            selected.append(match)
            covered.update(match.label)
            visible = trial
    if any(m.neighbors for m in selected):
        contextual = render(selected, neighbors=True)
        if len(assemble(contextual)[0]) <= limit:
            return contextual
    return visible


def _fit_cohort(table: Table, limit: int, *, compact: bool = False) -> tuple[Block, ...]:
    # The same heading can cover more rows than fit at a caller's smaller budget.
    rows: list[Row] = []
    visible: tuple[Block, ...] = ()
    for row in table.rows:
        trial = (table.render([*rows, row], None, compact=compact),)
        if len(assemble(trial)[0]) > limit:
            break
        rows.append(row)
        visible = trial
    return visible


def row_priority(block: Block, q: Question) -> float:
    """Use row-label evidence in a multi-source reply without discarding other sources."""
    if block.kind != "table" or not block.path or not block.path[-1].table:
        return 1.0
    label = next((cell for cell in cells(block.text) if cell), "")
    score, terms, exact = _label_match(label, q)
    # One ordinary word in an infobox (for example "Children") carries too
    # little evidence to take room from another source in the same reply.
    return 1.6 if exact and (len(terms) >= 2 or score >= 14) else 1.0
