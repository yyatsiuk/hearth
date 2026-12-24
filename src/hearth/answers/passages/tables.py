"""Select source rows by their labels and the context that identifies their table."""

import re
from calendar import month_abbr, month_name
from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from itertools import chain

from hearth.answers.passages.blocks import Block, assemble
from hearth.answers.passages.facts import diagram_facts, numeric_records, plan_cards
from hearth.answers.passages.forms import structured_prose
from hearth.answers.passages.labelled import (
    field_pairs,
    footnoted_fields,
    headed_prices,
    priced_list,
)
from hearth.answers.passages.list_requests import TABLE_NUMBER, list_request, nouns
from hearth.answers.passages.listing_cards import listing_cards
from hearth.answers.passages.listing_items import listing_items
from hearth.answers.passages.literal import named_words
from hearth.answers.passages.offer_cards import rental_cards
from hearth.answers.passages.ranking import coverage
from hearth.answers.passages.row_keys import DATE_KEY as _DATE_KEY
from hearth.answers.passages.row_keys import key_rows
from hearth.answers.passages.table_blocks import (
    IMAGE,
    LINK_TARGET,
    SUBHEADING,
    Row,
    Table,
    all_tables,
)
from hearth.answers.passages.table_headers import NUMBER_CELL, explicit_caption, uniform_cells
from hearth.answers.passages.table_notes import with_table_notes
from hearth.answers.passages.timetables import timetable
from hearth.reply_memo import per_reply
from hearth.text.markdown_cells import cells
from hearth.text.match_text import compatible
from hearth.text.period_text import DATE as _PERIOD_DATE
from hearth.text.period_text import DAY as _PERIOD_DAY
from hearth.text.period_text import QUALIFIER as _PERIOD_QUALIFIER

# A date, a code and a version are one value each. Split into digit groups, "2.14.1" was a
# repeat of "2.14.0", and "1.9.0 and 1.8.0" spelled a row "9.0.1" (a release table).
_TOKEN = re.compile(
    r"\d{1,2}/\d{1,2}/\d{4}|[a-z]{1,2}-\d+[a-z]*|(?<![^\W_])v?\d+(?:\.\d+)+[a-z]*|[^\W_]+", re.I
)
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
_COUNTED_COHORT = re.compile(r"\btop\s+(\d{1,2})\s+([^\W\d_]+)", re.I)
_FOOTNOTE = re.compile(r"\s*\(\d+\)\s*$")
US_SPELLINGS = re.compile(r"\bu\.s\.(?!\w)|\bunited states of america\b", re.I)
_AS_OF = re.compile(r"\s+as of\s+(?=\d|[a-z]+\s+\d)", re.I)
_PERIOD_YEARS = re.compile(r"(?:19|20)\d{2}(?:\s+(?:19|20)\d{2})*")
_YEAR_FIRST = re.compile(rf"(?:19|20)\d{{2}}\s+{_PERIOD_DAY.pattern}", re.I)


def _published_date(value: str) -> date:
    try:
        return datetime.strptime(value, "%m/%d/%Y").date()
    except ValueError:
        return date.min


@per_reply
def _words(text: str) -> tuple[str, ...]:
    plain = (
        US_SPELLINGS.sub("united states", compatible(LINK_TARGET.sub("]", text)))
        .lower()
        .replace("<br>", " ")
    )
    return tuple(_ALIASES.get(w, w) for w in _TOKEN.findall(plain) if w not in _STOP)


def _phrase(tokens: tuple[str, ...], query: str) -> bool:
    return bool(tokens and (" " + " ".join(tokens) + " ") in query)


@dataclass(frozen=True, slots=True)
class Question:
    words: frozenset[str]
    phrase: str
    raw: str
    count: int | None = None  # "top 10": how many rows of a list the question asks for
    counted: frozenset[str] = frozenset()  # the noun that count applies to, singular
    listed: frozenset[str] = frozenset()  # every noun naming a list asked for, singular
    names: frozenset[str] = frozenset()  # words written as names, codes or numbers

    @classmethod
    @per_reply
    def parse(cls, query: str) -> "Question":
        words = _words(query)
        raw = compatible(query).lower()
        count, counted, listed = list_request(raw, _words)
        phrase = " " + " ".join(words) + " "
        names = named_words(query) | frozenset(w for w in words if "." in w)
        return cls(frozenset(words), phrase, raw, count, counted, listed, names)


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


def projected_column(table: Table, q: Question) -> int | None:
    """The one asked column a wide table or an age schedule is cut down to."""
    column, _ = _column(table, q)
    if column is None:
        return None
    headers = cells(table.headers[0])
    age = _AGE.fullmatch(" ".join(_words(headers[column])))
    return column if age or len(headers) > 20 else None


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
    listed: bool = False  # the question asks for this table's rows as a list
    first: int | None = None  # at most this many of them, from the top
    tied: bool = False  # another row in this table matched about as well


def _label_match(label: str, q: Question) -> tuple[float, frozenset[str], bool]:
    label = compatible(label)
    label = _FOOTNOTE.sub("", IMAGE.sub("", label))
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
    if (
        ids & q.words
        and ids != {str(q.count)}
        and (
            len(ids) > 1
            or _ROW_ID.fullmatch(first)
            or (len(words) == 1 and len(first) > 1 and first.isdecimal())
        )
    ):
        # Form and date identifiers distinguish the subject from conditions that cite it.
        return 14 + len(shared) / 2, ids & q.words, True
    short = _words(_AS_OF.split(label.split("<br>", 1)[0].split(" (", 1)[0], maxsplit=1)[0])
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


def _row_match(
    row: Row,
    q: Question,
    qualifier: tuple[str, ...],
    caption: frozenset[str],
    column: frozenset[str],
) -> tuple[float, frozenset[str], bool]:
    strength, terms, exact = _label_match(row.label, q)
    qualified = (*qualifier, *_words(row.label))
    if qualifier and exact and _phrase(qualified, q.phrase):
        terms = frozenset(qualified)
        strength = 9 + min(5, len(terms))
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
    if caption and strength and q.words <= (caption | column | terms):
        # A comma can introduce the measurement basis after the named series.
        name = _words(row.label.split(",", 1)[0])
        if terms and q.words - terms - column and (exact or _phrase(name, q.phrase)):
            return max(strength, 8 + min(5, len(terms))), q.words, True
    return strength, terms, exact


def _named_columns(headers: Sequence[str], label: int, q: Question) -> list[frozenset[str]]:
    named = []
    for i, cell in enumerate(headers):
        words = _words(cell)
        # A column named by a name the question writes ("Kafka", "Pulsar") is a compared
        # item, not a field: the comparison page answers better than its table alone.
        if i != label and words and _phrase(words, q.phrase) and not q.names & set(words):
            named.append(frozenset(words))
    return named


def _counted_cohort(headers: Sequence[str], table: Table, q: Question) -> frozenset[str]:
    count = _COUNTED_COHORT.search(q.raw)
    if (
        count
        and len(table.rows) <= int(count[1])
        and any(_words(cell) == (count[2],) for cell in headers)
    ):
        return frozenset({count[2]})
    return frozenset()


def _listed(table: Table, q: Question) -> tuple[frozenset[str], int | None]:
    """The list nouns naming this table by heading, caption or column, and its row count."""
    if not q.listed:
        return frozenset(), None
    heading = table.block.path[-1].title if table.block.path else ""
    named = q.listed & nouns(" ".join((heading, table.caption, *cells(table.headers[0]))), _words)
    if number := TABLE_NUMBER.match(table.caption.lower()):
        named |= q.listed & {f"table {number[1]}"}
    return named, q.count if named & q.counted else None


def _caption_terms(table: Table) -> frozenset[str]:
    if explicit_caption(table.caption):
        caption = table.caption
    elif not table.caption and table.block.path:
        # A heading inside an HTML caption is emitted directly above its table.
        heading = table.block.path[-1]
        if heading.word_start + heading.words != table.block.word_start:
            return frozenset()
        caption = heading.title
    else:
        return frozenset()
    return frozenset(_words(re.sub("[⁰¹²³⁴⁵⁶⁷⁸⁹]+", "", caption)))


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
    listed, first = _listed(table, q)
    if listed:
        # A list asked for by name is answered by its rows from the top, ahead of
        # the rows the question happens to name.
        yield Match(20 + score, listed, True, table=table, listed=True, first=first)
    headers = cells(table.headers[0])
    age = column is not None and _AGE.fullmatch(" ".join(_words(headers[column])))
    project = projected_column(table, q)
    labels = []
    qualifier = _words(headers[0]) if uniform_cells(headers) else ()
    # A statistical series is identified jointly by its caption (basis and units),
    # column (period), and row (measure). A superscript footnote is not part of a unit.
    caption_terms = _caption_terms(table) if column is not None else frozenset()
    column_terms = frozenset(_words(headers[column])) if column is not None else frozenset()
    large = sum(len(r.lines) for r in table.rows) > _MAX_COHORT_ROWS
    keys = key_rows(
        [[cells(line) for line in r.lines] for r in table.rows],
        table.label_column,
        _words,
        q.phrase,
        q.names,
    )
    for n, row in enumerate(table.rows):
        strength, terms, exact = _row_match(row, q, qualifier, caption_terms, column_terms)
        if not strength and n in keys and (large or keys[n][0] >= _DATE_KEY):
            # A name, symbol, code or date in another cell keys the row (passage_row_keys).
            # A short table shows whole, with the rows around the named one, unless a full
            # date keys the row.
            (strength, terms), exact = keys[n], True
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
        yield from _row_ties(labels, q)
    elif cohort := _counted_cohort(headers, table, q):
        # The question names a column and asks for the cohort, even without a row name.
        yield Match(10 + score, cohort, True, table=table)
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
    elif (
        len(named := _named_columns(headers, table.label_column, q)) >= 2
        and len(table.rows) <= _MAX_COHORT_ROWS
        and 2 * len(q.words.intersection(chain.from_iterable(map(_words, headers)))) >= len(q.words)
    ):
        # Two columns the question names ("low price", "high price") name a short table
        # that holds most of what it asks; a flight table's "Departure" and "Arrival"
        # do not answer a question about a flight's status, origin and destination.
        yield Match(8 + score, frozenset().union(*named), True, table=table)


def _row_ties(matches: Sequence[Match], q: Question) -> Iterator[Match]:
    # One more named word is worth a full point; the fraction of a label covered
    # can differ by less. A named group qualifier is explicitly worth 0.7.
    best = max(matches, key=lambda m: m.score)
    qualifiers = (
        q.words.intersection(_words(best.row.group)) if best.row and best.row.group else frozenset()
    )
    near = set()
    for match in matches:
        # Only an additional *asked* group qualifier is grounds for the lower margin.
        more = qualifiers and match.row and qualifiers.difference(_words(match.row.group))
        if round(best.score - match.score, 6) < (0.7 if more else 1.0):
            near.add(id(match))
    for m in matches:
        yield replace(m, tied=True) if len(near) > 1 and id(m) in near else m


def _render_matches(
    matches: Sequence[Match], *, include_neighbors: bool = False
) -> Iterator[Block]:
    tables: dict[tuple[int, int | None], tuple[Table, list[Row]]] = {}
    for match in matches:
        if match.table:
            key = (id(match.table), match.column)
            _, rows = tables.setdefault(key, (match.table, []))
            if match.row:
                rows.append(match.row)
                if include_neighbors and match.neighbors:
                    i = match.table.rows.index(match.row)
                    rows.extend(match.table.rows[max(0, i - 1) : i + 2])
            elif match.column is not None:
                rows[:] = [
                    r
                    for r in match.table.rows
                    if any(
                        match.column < len(cells) and cells[match.column]
                        for cells in map(cells, r.lines)
                    )
                ]
            else:
                rows[:] = match.table.rows[: match.first]
        elif match.block:
            yield match.block
    for (_, column), (table, rows) in tables.items():
        included = set(rows)
        yield table.render(tuple(row for row in table.rows if row in included), column)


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


def _headed_values(page: Sequence[Block], q: Question) -> Iterator[Match]:
    for block in page:
        if block.kind != "table" or not block.path or block.text.count("\n") != 1:
            continue
        label = _words(block.path[-1].title)
        values = cells(block.text.split("\n", 1)[0])
        if len(label) >= 2 and _phrase(label, q.phrase) and any(map(NUMBER_CELL.fullmatch, values)):
            # A one-line Markdown table can be a single value with its label above it.
            yield Match(8 + len(label), frozenset(label), True, block=block)


def _focus_rows(page: tuple[Block, ...], query: str, limit: int) -> tuple[Block, ...]:
    """Prefer a bounded, citable extract when a question identifies a structured answer."""
    q = Question.parse(query)
    if not q.words:
        return ()
    tables = all_tables(page)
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
    ranked = sorted(chain(candidates, forms, _headed_values(page, q)), key=lambda m: -m.score)
    if not ranked:
        priced = priced_list(page, query, q.words, limit)
        return (priced,) if priced else ()
    best = ranked[0]
    if (
        best.table
        and best.row is None
        and best.column is None
        and not best.label
        and (len(best.table.rows) > _MAX_COHORT_ROWS)
    ):
        links = bool(q.words & {"book", "buy", "link", "links", "url", "urls"})
        return _fit_cohort(best.table, limit, compact=not links)
    if not best.exact and best.score < 9:
        return ()
    # A second requested label is an independent answer. A repetition of the first
    # label in another table, or a longer row just mentioning it, is not.
    return _fit_matches(ranked, limit, q)


def _rows_or_cards(
    page: tuple[Block, ...], query: str, q: Question, limit: int
) -> tuple[Block, ...]:
    rows = _focus_rows(page, query, limit)
    cards = listing_cards(page, q.words, _words, limit, q.raw)
    if not cards or not rows:
        return cards or rows
    # The answer covering more of the question wins and ties keep the labelled rows: a
    # trim table matched on one code ("LE Auto (SE)") loses to cards with year, model,
    # price and mileage; a spec row "Battery life" beats a grid of accessories.
    return cards if len(coverage(cards, query)) > len(coverage(rows, query)) else rows


def focus(page: tuple[Block, ...], query: str, limit: int) -> tuple[Block, ...]:
    q = Question.parse(query)
    if focused := diagram_facts(page, q.phrase, limit) or plan_cards(page, query, limit):
        return focused
    if focused := (
        timetable(page, q.phrase, limit)
        or rental_cards(page, q.phrase, q.words, limit)
        or _rows_or_cards(page, query, q, limit)
    ):
        return with_table_notes(page, focused, limit)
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
    return listing_items(page, query, limit)


def _table_scope(table: Table) -> frozenset[str]:
    heading = table.block.path[-1].title if table.block.path else ""
    return frozenset(_words(f"{heading} {table.caption}"))


def _same_columns(left: Table, right: Table) -> bool:
    return len(left.headers) == len(right.headers) and all(
        tuple(_words(_FOOTNOTE.sub("", cell)) for cell in cells(a))
        == tuple(_words(_FOOTNOTE.sub("", cell)) for cell in cells(b))
        for a, b in zip(left.headers, right.headers, strict=True)
    )


def _distinct_row(match: Match, selected: Sequence[Match], requested: frozenset[str]) -> bool:
    if not match.row or not match.table:
        return False
    peers = [prior for prior in selected if prior.row is not None and prior.label == match.label]
    scope = _table_scope(match.table)
    if not peers or not scope:
        return False
    for prior in peers:
        if prior.table is None or not _same_columns(prior.table, match.table):
            return False
        before = _table_scope(prior.table)
        if not before or scope == before:
            return False
        # The same total can appear in several breakdowns. Repeat it only when
        # each scope is explicitly requested.
        if prior.row == match.row and not (
            (scope - before) & requested and (before - scope) & requested
        ):
            return False
    return True


def _named_beside(match: Match, selected: Sequence[Match]) -> bool:
    """Whether the question writes this row's whole label and the row stands in a table already
    shown, under a label not yet shown there.

    "Total revenues, net income attributable to common stockholders" showed the last row of an
    income statement and total revenues from another table: neither the statement's own total
    revenues nor its net income, whose words were covered (recorded agent runs, 2026-12-23).
    """
    if not match.row or not match.table:
        return False
    beside = [m for m in selected if m.table is match.table and m.row]
    label = frozenset(_words(_FOOTNOTE.sub("", match.row.label)))
    return (
        bool(beside)
        and len(label) >= 2
        and label <= match.label
        and all(m.label != match.label for m in beside)
    )


def _render(matches: Sequence[Match], *, neighbors: bool = False) -> tuple[Block, ...]:
    return tuple(
        sorted(_render_matches(matches, include_neighbors=neighbors), key=lambda b: b.start)
    )


def _table_context(selected: list[Match], ranked: Sequence[Match], limit: int) -> tuple[Block, ...]:
    # Reserve all specifically requested answers first. Expand only the tables
    # that made the cut, before adding optional timetable neighbors.
    groups: dict[int, list[Match]] = defaultdict(list)
    for m in ranked:
        if m.tied and m.table:
            groups[id(m.table)].append(m)
    picked = {id(m) for m in selected}
    for ties in groups.values():
        if not any(id(m) in picked for m in ties):
            continue
        first = ties[0]
        # A comparison can name several rows independently, each with its own
        # exact key (including fields transposed into rows). Only a shared or
        # partial key leaves the identity of the requested row unresolved.
        named = all(m.exact for m in ties) and len({m.label for m in ties}) == len(ties)
        if first.column is None and not named:
            whole = replace(first, row=None)
            trial = [m for m in selected if m.table is not first.table] + [whole]
            if len(assemble(_render(trial))[0]) <= limit:
                selected = trial
                continue
        # Oversize table: retain the longest prefix of tied rows that fits beside
        # the other answers. Measure groups rather than rerendering once per row.
        extra = [m for m in ties if id(m) not in picked]
        lo, hi = 0, len(extra)
        while lo < hi:
            n = (lo + hi + 1) // 2
            if len(assemble(_render([*selected, *extra[:n]]))[0]) <= limit:
                lo = n
            else:
                hi = n - 1
        selected = [*selected, *extra[:lo]]
    if any(m.neighbors for m in selected):
        contextual = _render(selected, neighbors=True)
        if len(assemble(contextual)[0]) <= limit:
            return contextual
    return _render(selected)


def _fit_matches(
    ranked: Sequence[Match], limit: int, question: Question | None = None
) -> tuple[Block, ...]:
    best = ranked[0]
    selected = [best]
    visible = _render(selected)
    if len(assemble(visible)[0]) > limit:
        if best.table and best.row is None and best.column is None:
            return _fit_cohort(best.table, limit, first=best.first)
        return ()
    if best.listed:
        # Each other table the question lists by name joins while it fits. Facts the
        # question asks for besides the list are then matched as usual.
        for match in ranked[1:]:
            if match.listed and len(assemble(trial := _render([*selected, match]))[0]) <= limit:
                selected.append(match)
                visible = trial
        tables = {m.table for m in selected}
        ranked = [m for m in ranked if not m.listed and m.table not in tables]
        if not ranked or not (ranked[0].exact or ranked[0].score >= 9):
            return visible
        best = ranked[0]
        if len(assemble(trial := _render([*selected, best]))[0]) > limit:
            return visible
        selected.append(best)
        visible = trial
    covered = set(best.label)
    requested = question.words if question else frozenset()
    # A shared label ("Glaze (east)", "Glaze (west)") earns the same points in
    # either row. Source order is a display choice, not evidence for one answer.
    for match in ranked[1:]:
        if not best.label or not match.exact or not match.label or match.score < best.score * 0.70:
            continue
        if (
            (not (match.label - covered) or (match.label & covered and match.table != best.table))
            and not _distinct_row(match, selected, requested)
            and not _named_beside(match, selected)
        ):
            continue
        trial = _render([*selected, match])
        if len(assemble(trial)[0]) <= limit:
            selected.append(match)
            covered.update(match.label)
    return _table_context(selected, ranked, limit)


def _fit_cohort(
    table: Table, limit: int, *, compact: bool = False, first: int | None = None
) -> tuple[Block, ...]:
    # The same heading can cover more rows than fit at a caller's smaller budget.
    rows: list[Row] = []
    visible: tuple[Block, ...] = ()
    for row in table.rows[:first]:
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
