"""Interpret table selectors using the source header and cell boundaries."""

import re
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, replace
from functools import lru_cache
from typing import NamedTuple

from hearth.engine.table.bind import TIME_NAME, YEAR, Binding, column_kinds, resolve
from hearth.engine.table.header import Stacked
from hearth.engine.table.keyed_rows import parts
from hearth.engine.table.periods import Span, in_question, periods, plain_years, spans, whole_number
from hearth.text.match_text import compatible

_WORD = re.compile(r"(?:(?<!\w)-(?=\d))?\w+(?:[-.'/\u2019]\w+)*")
# Question syntax is not evidence from a cell: "is" matched "Santa Barbara Is."
# and displaced the other reviewed earthquakes in the USGS weekly file.
_QUESTION = re.compile(
    r"^(?:what|which|where|who|how much|how many)\s+(?:is|are|was|were)\s+", re.I
)
_FILE_ORDER = re.compile(r"(?:^in file order\b[\s,;:]*|\bin file order\s*(?:[,;:]|[?.!]*$))", re.I)
_ORDINAL = re.compile(r"\bthe\s+(?:first|last)\s+", re.I)
_KEY = re.compile(r"(?:^|[_\W])(?:id|identifier|code|key|number|year|date|time|period)$")
# A wide table names one column per year: FAOSTAT's Y2015, a plain 2015, World Bank's
# "2015 [YR2015]". A year the question names selects that column (2026-11-30 FAOSTAT run).
_YEAR_COLUMN = re.compile(rf"[A-Za-z]{{0,2}} ?({YEAR})(?: ?\[[A-Za-z]{{0,4}}\d{{4}}\])?")
_UNIT = re.compile(r"(?:^|[_\W])units?(?:$|[_\W])")
_TIME = TIME_NAME
# A column that says which row it is: the nine Route 101 counts of a county came without
# their places (Caltrans's DESCRIPTION, 2026-11-30).
_NAMING = re.compile(r"(?:^|[_\W])(?:description|name|location|place|title|label)(?:$|[_\W])")
_TIME_NAMES = {"time_period", "time period", "year", "date", "period", "time"}
FUNCTION_WORDS = frozenset(
    {"a", "an", "and", "as", "at", "by", "for", "from", "in", "of", "on", "or", "per", "the", "to"}
)
_QUESTION_HELPERS = FUNCTION_WORDS | {
    "what",
    "which",
    "where",
    "who",
    "its",
    "is",
    "are",
    "was",
    "were",
    "first",
    "last",
}
# The measure of a long table when none is named: FAOSTAT's Value, SDMX-CSV's OBS_VALUE.
_VALUE_NAMES = ("obs_value", "value", "observation value")


def year_column(name: object) -> str | None:
    """The year a column's name is, or None."""
    match = _YEAR_COLUMN.fullmatch(compatible(str(name)).strip()) if name is not None else None
    return match[1] if match else None


def _words(value: str) -> tuple[str, ...]:
    return tuple(_WORD.findall(compatible(value).casefold()))


def _spans(words: tuple[str, ...]) -> Iterator[str]:
    return (
        " ".join(words[i : i + n])
        for n in range(min(12, len(words)), 0, -1)
        for i in range(len(words) - n + 1)
    )


@dataclass(frozen=True)
class Query:
    phrases: frozenset[str]
    label: Callable[[str], tuple[str, bool]]
    digits: frozenset[str]
    whole: str
    parts: tuple[str, ...] = ()
    upper: frozenset[str] = frozenset()  # words the question wrote in capitals: "AS", "IN"
    source: str = ""  # the selectors with their original spelling
    file_order: bool = False
    question: bool = False

    @classmethod
    def parse(
        cls,
        query: str,
        upper: frozenset[str] | None = None,
        blocked: frozenset[str] = frozenset(),
        *,
        question: bool = False,
    ) -> "Query":
        query = compatible(query.strip())
        file_order = upper is None and bool(_FILE_ORDER.search(query))
        if upper is None:
            question = file_order or query.endswith("?") or bool(_QUESTION.match(query))
        if file_order:
            query = _FILE_ORDER.sub("", query).strip()
            query, ordinals = _ORDINAL.subn("", query, count=1)
            if ordinals:
                query = re.sub(r"\s+row[?.!]*$", "", query, flags=re.I)
        if upper is None and (file_order or query.endswith("?")):
            query = _QUESTION.sub("", query)
        words = _words(query)[:64]
        phrases = frozenset(_spans(words))
        if upper is None:
            upper = frozenset(
                w.casefold() for w in _WORD.findall(query) if len(w) > 1 and w.isupper()
            )

        helpers = _QUESTION_HELPERS if question else FUNCTION_WORDS

        def plain(part: str) -> bool:
            """A function word alone, written in lower case, names nothing.

            "of" from "United States of America" made "Beer of barley" a row key beside Wheat,
            and "as" from "as of 1 July" matched American Samoa's ISO code "AS" (FAOSTAT, UN
            WPP2024, 2026-11-30). Written in capitals ("AS") it is a code the caller asked for.
            """
            words = part.split()
            return helpers.issuperset(words) and not upper.issuperset(words)

        @lru_cache(maxsize=8192)
        def label(cell: str) -> tuple[str, bool]:
            parts = _words(cell)
            full = " ".join(parts)
            if full and full in phrases and not plain(full):
                return full, True
            # Labels, unlike paragraphs, can identify a row by a whole-word fragment.
            if len(parts) <= 16:
                for part in _spans(parts):
                    if (
                        part in phrases
                        and len(part) >= 2
                        and any(c.isalpha() for c in part)
                        and not plain(part)
                        and blocked.isdisjoint(part.split())
                    ):
                        return part, False
            return "", False

        digits = frozenset(re.findall(r"\d+", query))
        return cls(
            phrases,
            label,
            digits,
            " ".join(words),
            parts(query),
            upper,
            query,
            file_order,
            question,
        )

    def for_sheet(self, positions: frozenset[int], columns: frozenset[str]) -> "Query":
        """The question as one sheet reads it: less the words a binding took, and with no
        column's name inside a label fragment.

        A column name is not a word a row holds: "RTE" matched "JCT. RTE. 101" in other
        routes' descriptions. A cell that is the whole phrase still matches ("Area
        harvested" beside an Area column).
        """
        rest = " ".join(w for i, w in enumerate(self.whole.split()) if i not in positions)
        sheet = Query.parse(rest, self.upper, columns, question=self.question)
        return replace(sheet, parts=self.parts, upper=self.upper, source=self.source)

    def identifies(self, cell: object, *, dates: bool = False) -> str:
        """An identifier cell as the question names it, never by a lower-case function word."""
        helpers = _QUESTION_HELPERS if self.question else FUNCTION_WORDS
        for text in (compatible(str(cell)).casefold(), whole_number(cell, dates=dates).casefold()):
            if text in self.phrases and (text not in helpers or text in self.upper):
                return text
        return ""


def _keys(first: Sequence[object], ids: frozenset[int]) -> tuple[frozenset[int], set[int]]:
    # A zero-padded integer is a code. Earlier numeric fields give context, not row matches.
    padded: set[int] = set()
    for i, value in enumerate(first):
        digits = compatible(str(value))
        if not digits.isdecimal():
            break
        if len(digits) > 1 and digits.startswith("0"):
            padded.add(i)
    ids = ids.union(padded)
    keys = set(ids).union(range(max(padded, default=-1)))
    for i, cell in enumerate(first):
        if i not in keys and not (isinstance(cell, str) and any(c.isalpha() for c in cell)):
            break
        keys.add(i)
    keys.add(0)
    return ids, keys


def _value_column(names: Sequence[str], keys: set[int]) -> list[int]:
    for wanted in _VALUE_NAMES:
        for i, name in enumerate(names):
            if name == wanted and i not in keys:
                return [i]
    return []


class RowMatch(NamedTuple):
    rank: tuple[int, int, int]
    indices: list[int]
    words: frozenset[str]  # the question's words the row's labels hold: its key
    found: frozenset[str]  # those words and the identifiers it matched
    excluded: bool = False  # a bound column holds none of its values
    bound: frozenset[str] = frozenset()  # the bindings the row holds, by label
    dated: frozenset[str] = frozenset()  # periods asked that a date cell lies in: "2023 in month"


_EXCLUDED = RowMatch((0, 0, 0), [], frozenset(), frozenset(), excluded=True)
# A row's bound columns, the key words and binding labels it holds, and whether it holds all.
type Bound = tuple[list[int], frozenset[str], frozenset[str], bool]


@dataclass(frozen=True)
class Columns:
    width: int
    keys: tuple[int, ...]
    identifiers: frozenset[int]
    selected: tuple[int, ...]
    catalog: tuple[str, ...]
    only_header: bool
    periods: tuple[int, ...] = ()  # year columns the question names, shown one per line
    units: tuple[int, ...] = ()  # shown beside a measure: "t" says the value is in tonnes
    times: tuple[int, ...] = ()  # a period or date key, which dates the value
    bindings: tuple[Binding, ...] = ()  # a column named with a value: RTE 101
    implied: tuple[str, ...] = ()  # bare numbers before a column, held back: "50 Rank"
    naming: tuple[int, ...] = ()  # a column that names or describes the row
    dated: tuple[int, ...] = ()  # columns of dates, whatever they are called
    names: tuple[str, ...] = ()  # the header's text, for a note
    ranges: tuple[Span, ...] = ()  # "2023-01 to 2023-06"
    years: frozenset[str] = frozenset()  # asked years a column of their own answers
    value: tuple[int, ...] = ()  # the value column selected when the question names none

    @classmethod
    def infer(
        cls,
        header: Sequence[object],
        first: Sequence[object],
        query: Query,
        dropped: frozenset[str] = frozenset(),
        *,
        implicit: bool = False,
    ) -> "Columns":
        names = [" ".join(_words(str(v))) if v is not None else "" for v in header]
        ids = frozenset(i for i, k in enumerate(names) if _KEY.search(k) or k.endswith("year"))
        ids, keys = _keys(first[: len(header)], ids)
        selected = [i for i, key in enumerate(names) if key and key in query.phrases]
        # Only an unambiguous alphanumeric code prefix can abbreviate a measure.
        for word in query.phrases:
            if word.isalnum() and any(c.isdigit() for c in word) and any(c.isalpha() for c in word):
                matches = [i for i, key in enumerate(names) if key.startswith(word)]
                if len(matches) == 1 and matches[0] not in selected:
                    selected.append(matches[0])
        # A year column is one line of its own however it is asked: "2015" or "Y2015" (FAOSTAT
        # Y2015..Y2022 showed five of eight columns, the rest cut without a word, 2026-11-30).
        period_columns = [
            i for i, v in enumerate(header) if year_column(v) in query.digits and i not in keys
        ]
        selected += [i for i in period_columns if i not in selected]
        # A year the second row of a two-row header labels names its column too ("Estimate 2023").
        stacked = [
            i
            for i, v in enumerate(header)
            if isinstance(v, Stacked) and v.year in query.digits and i not in keys
        ]
        selected += [i for i in stacked if i not in selected]
        value: list[int] = []
        if not set(selected) - keys:
            value = _value_column(names, keys)
            selected += value
        # In an all-text table the first value alone cannot distinguish keys from measures.
        measure_indices = set(range(len(header))) - keys or set(range(1, len(header))) - ids
        measures = [
            str(v) for i, v in enumerate(header) if i in measure_indices and v not in (None, "")
        ]
        # Keep codes sharing the question's numeric components visible in a wide catalog.
        measures.sort(
            key=lambda name: -len(query.digits.intersection(re.findall(r"\d+", compatible(name))))
        )
        catalog = (
            ()
            if measure_indices.intersection(selected)
            else tuple(measures or [str(v) for v in header if v not in (None, "")])
        )
        direct, implied = resolve(
            [tuple(n.split()) for n in names],
            query.whole.split(),
            dropped,
            query.source,
            question=query.question,
            kinds=column_kinds(names, first),
        )
        return cls(
            len(header),
            tuple(sorted(keys)),
            ids,
            tuple(sorted(selected)),
            catalog,
            query.whole in names,
            tuple(period_columns),
            tuple(
                i for i, name in enumerate(names) if _UNIT.search(name) and i not in period_columns
            ),
            # SDMX's TIME_PERIOD before its WORK_PERIOD: a plainer name is the date.
            tuple(
                sorted(
                    (i for i in ids if _TIME.search(names[i])),
                    key=lambda i: (names[i] not in _TIME_NAMES, i),
                )
            ),
            (*direct, *implied) if implicit else direct,
            tuple(b.label for b in implied),
            tuple(i for i, name in enumerate(names) if _NAMING.search(name))[:1],
            tuple(i for i, v in enumerate(first[: len(header)]) if periods(v)),
            tuple(" ".join(str(v).split()) if v is not None else "" for v in header),
            spans(query.source),
            frozenset(year for i in period_columns if (year := year_column(header[i])))
            | {v.year for v in header if isinstance(v, Stacked) and v.year in query.digits}
            | plain_years(
                query.digits, [first[i] for i in ids if i < len(first) and _TIME.search(names[i])]
            ),
            tuple(value),
        )

    def projection(
        self,
        labels: list[int],
        limit: int,
        *,
        periods: bool = True,
        row: Sequence[object] | None = None,
    ) -> tuple[int, ...]:
        selected = [i for i in self.selected if periods or i not in self.periods]
        measures = [i for i in selected if i not in self.keys] or list(selected)
        units = [
            i
            for i in (self.units if measures or not periods else ())
            if row is None or (i < len(row) and row[i] not in (None, ""))
        ]
        # Keep the requested value, the cells that matched the question, its date and unit
        # even when keys alone fill the budget: an SDMX-CSV export has 30 key columns.
        # The asked columns come before the remaining keys; what still does not fit is
        # named in the reply (table_scan.py).
        order = (
            *self.keys[:1],
            *measures[:1],
            *labels,
            *self.times[:1],
            *units,
            *selected,
            *self.naming,
            *self.keys,
        )
        return tuple(sorted(list(dict.fromkeys(order))[:limit]))

    def bound(self, row: Sequence[object]) -> "Bound":
        """The bound columns' positions and key words, the labels the row holds, and
        whether it holds them all.

        Bindings on one column are alternatives; bindings on different columns must all hold.
        """
        held: dict[int, set[str]] = {}
        labels: set[str] = set()
        for binding in self.bindings:
            cell = row[binding.column] if binding.column < len(row) else None
            words = _words(str(cell)) if cell is not None else ()
            keys = held.setdefault(binding.column, set())
            if values := binding.held(cell, words):
                keys.update(binding.keys(values))
                labels.add(binding.label)
        complete = all(held.values())
        return list(held), frozenset().union(*held.values()), frozenset(labels), complete

    def match(self, row: Sequence[object], query: Query) -> RowMatch:
        bound_columns: list[int] = []
        bound_words: frozenset[str] = frozenset()
        bound_labels: frozenset[str] = frozenset()
        if self.bindings:
            bound_columns, bound_words, bound_labels, complete = self.bound(row)
            if not complete:
                # The bindings it holds still count as held: CNTY QZ beside RTE 999.
                return _EXCLUDED._replace(bound=bound_labels)
        indices: list[int] = list(bound_columns)
        labels: set[str] = set()
        exact: set[str] = set()
        identifiers: set[str] = set()
        dated: set[str] = set()
        for i in self.dated:
            if i < len(row) and (
                asked := in_question(row[i], query.phrases, self.ranges, self.years)
            ):
                identifiers.update(asked)
                indices.append(i)
                dated.update(f"{period} in {self.names[i]}" for period in asked)
        for i, cell in enumerate(row):
            if i >= self.width:
                break
            if (
                cell is not None
                and i in self.identifiers
                and (named := query.identifies(cell, dates=i in self.times))
            ):
                identifiers.add(named)
                indices.append(i)
            if isinstance(cell, str) and any(c.isalpha() for c in cell):
                part, full = query.label(cell)
                if part:
                    indices.append(i)
                    labels.update(part.split())
                    if full:
                        exact.add(part)
        # Each bound column counts as a label held exactly.
        held = len(bound_columns)
        rank = (len(labels) + held, len(exact) + held, len(identifiers))
        words = frozenset(labels) | bound_words
        return RowMatch(
            rank, indices, words, words | identifiers, bound=bound_labels, dated=frozenset(dated)
        )
