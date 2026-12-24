"""Which rows of a table a question keeps, and the reply that shows them."""

import math
import re
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from heapq import merge
from itertools import chain, islice

from hearth.engine.table.bind import YEAR
from hearth.engine.table.header import series_header, with_unit
from hearth.engine.table.keyed_rows import KeyGroups, alternate, words
from hearth.engine.table.names import kept_keys, part_names, unheld
from hearth.engine.table.periods import spans
from hearth.engine.table.query import Columns, Query, RowMatch
from hearth.engine.table.rows import MAX_COLUMNS, Match, aligned, row_item
from hearth.engine.table.sheet_names import named_sheets, without
from hearth.engine.table.widen import Added, asked, differing, lists_named, values, widened
from hearth.text.markdown_table import cell, table
from hearth.text.match_text import compatible

MAX_ROWS = 12
# Rows a reply can show grow with its size limit, about 60 characters a row: twelve
# rows of 77 were all a 20,000-character reply showed (Caltrans truck counts, 2026-11-30).
MAX_SHOWN = 1000
MAX_WIDTH = 16384  # Excel's physical column limit.
# This many matched rows show every column instead of asking for a column name: DOR's
# Seattle row came without its three rates, and a second call was needed (2026-11-26).
FEW_ROWS = 5
_YEAR = re.compile(YEAR)
_NAMES_LEFT = 200  # characters of names listed beside values
_NO_MATCH = RowMatch((0, 0, 0), [], frozenset(), frozenset())


_LAST_ROW = "Last matching row in file order:"


@dataclass
class Selection:
    query: Query
    limit: int
    best: tuple[int, int, int] = (0, 0, 0)
    matches: int = 0
    sample: list[Match] = field(default_factory=list)
    first_header: str = ""
    units: dict[str, str] = field(default_factory=dict)  # display only; saves keep the source names
    can_export: bool = True  # extensionless CSVs are projected only for inline reads
    partial: bool = False
    named_column: bool = False
    column_only: bool = False
    stop_at: float = math.inf
    timed_out: bool = False
    keys: KeyGroups[Match] = field(default_factory=lambda: KeyGroups(MAX_ROWS))
    columns: set[str] = field(default_factory=set)
    absent: list[str] = field(default_factory=list)
    wanted: list[frozenset[str]] = field(default_factory=list)  # each part's names
    cut: list[str] = field(default_factory=list)  # asked columns no table line could hold
    start: int = 0  # matched rows before the first one shown: the caller's offset
    capacity: int = 0  # matched rows kept to show; 0 sizes it from the limit
    dropped: frozenset[str] = frozenset()  # bindings no row held, read as plain words
    seen: set[str] = field(default_factory=set)  # bindings that applied to a sheet
    strict: set[str] = field(default_factory=set)  # those the question states as comparisons
    held_bindings: set[str] = field(default_factory=set)  # bindings some row held
    binding_words: dict[str, frozenset[str]] = field(default_factory=dict)  # a binding's values
    conditions: dict[str, int] = field(default_factory=dict)  # a binding's column
    unbound: list[str] = field(default_factory=list)  # bindings to report as held by none
    implicit: bool = False  # also bind the bare numbers before a column name: "50 Rank"
    implied: set[str] = field(default_factory=set)  # those candidates a sheet offered
    current: Columns | None = None  # the sheet being scanned
    scanned: int = 0  # rows matched against the question, across sheets
    last: Match | None = None  # separate first-page preview for a single matching key
    words: tuple[str, ...] = ()  # its question words, less what bindings took
    sheets: tuple[str, ...] = ()  # the sheets the question names, the only ones searched
    others: int = 0  # the workbook's other sheets
    dated: tuple[str, ...] = ()  # periods asked, and the date column each was found in
    absent_years: list[str] = field(default_factory=list)  # asked years no matched row has
    terse: bool = False  # the first line at its shortest, to keep a row
    timed: bool = False  # a sheet has a column that dates its rows

    def __post_init__(self) -> None:
        if not self.capacity:
            self.capacity = max(MAX_ROWS, min(MAX_SHOWN, self.limit // 60))
        self.keys = KeyGroups(self.start + self.capacity + 1)

    def expired(self) -> bool:
        """Past the scan's own limit: stop with what was found, not be killed with nothing."""
        if time.monotonic() >= self.stop_at:
            self.timed_out = True
        return self.timed_out

    def choose_sheets(self, titles: Sequence[str]) -> Sequence[str]:
        """The sheets to search: those the question names, or every one."""
        self.sheets = named_sheets(titles, self.query.whole)
        self.others = len(titles) - len(self.sheets)
        return self.sheets or titles

    def _sheet_words(self) -> frozenset[str]:
        return frozenset(word for name in self.sheets for word in words(name))

    def _less_sheets(self, header: Sequence[object]) -> Query:
        """The question less the names of the sheets it asks for: they are no row's words."""
        columns = [" ".join(words(str(value))) for value in header]
        rest = self.query.source
        for sheet in self.sheets:
            rest = without(sheet, rest, columns)
        if rest == self.query.source:
            return self.query
        asked = Query.parse(rest, self.query.upper, question=self.query.question)
        return replace(asked, parts=self.query.parts)

    def _names(self) -> list[frozenset[str]]:
        """Each part's names (table_names.py); none for a question in one part.

        Without commas the capitalised words can be several names of one column, any of
        which a row may hold: "Korea Mexico Germany 2023 hours" is three countries.
        """
        if len(self.query.parts) <= 1:
            return []
        return part_names(self.query.parts, frozenset(self.columns) | self._sheet_words())

    def cannot_hold(self, present: frozenset[str]) -> bool:
        """A row whose label words are among `present` cannot be kept.

        Rows are kept by the question's words their labels hold: a row whose words are all
        within another row's goes (keyed_rows.py). So a row that can hold no more than a
        subset of a key already found is skipped before its cells are matched. A sheet
        with bindings keys rows by bound values its shared strings do not show: no skip.
        """
        if self.current is not None and self.current.bindings:
            return False
        return any(present < key for key in self.keys.groups)

    def bound_columns(self) -> tuple[int, ...]:
        """The columns the sheet being scanned binds, in order; none before its header is read."""
        if self.current is None or self.current.only_header:
            return ()
        return tuple(sorted({binding.column for binding in self.current.bindings}))

    def excludes(self, row: Sequence[object]) -> bool:
        """Whether a row holds none of a bound column's values, counted as `scan` counts it.

        `row` need hold only the bound columns' cells (`bound_columns`): `Columns.match` reads
        no other cell of a row it excludes, so a wide numeric row is ruled out without
        decoding its other cells (a 300-column sheet cost 4 µs a cell, 2026-12-20).
        """
        if self.current is None:
            return False
        _, _, labels, complete = self.current.bound(row)
        if complete:
            return False
        self.scanned += 1
        self.held_bindings.update(labels)
        return True

    def cannot_rank(self, row: Sequence[str]) -> bool:
        """A text row that cannot be kept, judged from the question's words in its text.

        Every word of a matched label is in the row's text, so those words bound the row's
        key. Matching each cell cost 6 µs a row: FAOSTAT's 520 MiB production file (4.2
        million rows) took 28 s to scan, past a read's budget (2026-11-30).
        """
        bound: frozenset[str] = frozenset()
        if self.current is not None and self.current.bindings:
            _, bound, labels, complete = self.current.bound(row)
            self.held_bindings.update(labels)
            if not complete:
                return True  # a bound column holds none of its values
        if not self.keys.groups:
            return False
        text = compatible("\x1f".join(row)).casefold()
        # A question in parts keeps only rows holding one of its names.
        if self.wanted and not any(w in text for names in self.wanted for w in names):
            return True
        present = frozenset(word for word in self.words if word in text) | bound
        return any(present < key for key in self.keys.groups)

    def _candidates(
        self, rows: Iterator[Sequence[object]], text_rows: bool
    ) -> Iterator[Sequence[object]]:
        """Rows until the time limit, less text rows that cannot rank."""
        for n, row in enumerate(rows):
            if n % 256 == 0 and self.expired():
                return
            # CSV cells are text.
            if text_rows and self.cannot_rank(row):  # type: ignore[arg-type]
                continue
            yield row

    def scan(self, name: str, rows: Iterator[Sequence[object]], *, text_rows: bool = False) -> None:
        # Series detection can pull rows past the header window before inferring columns.
        self.current = None
        header, unit, rows = series_header(rows)
        if not header:
            return
        if len(header) > MAX_WIDTH:
            raise ValueError("Too many columns")
        self.units[name] = unit
        first = next((row for row in rows if any(v not in (None, "") for v in row)), ())
        asked = self._less_sheets(header)
        columns = Columns.infer(header, first, asked, self.dropped, implicit=self.implicit)
        taken = frozenset().union(*(binding.positions for binding in columns.bindings))
        # A bound column's name and value are not loose words a row's labels can hold.
        names = frozenset(word for value in header for word in words(str(value)))
        query = asked.for_sheet(taken, names)
        self.timed |= bool(columns.times or columns.dated)
        self.current, self.words = columns, tuple(dict.fromkeys(query.whole.split()))
        self._note_bindings(columns)
        # The punctuation in "Total Population, as of 1 July" took "population" for a row name.
        self.columns.update(names)
        self.wanted = self._names()
        self.named_column |= bool(columns.selected)
        # A named column takes precedence over a row mentioning its name on another sheet.
        if self.column_only and not columns.only_header:
            return
        if columns.only_header and not self.column_only:
            self.column_only = True
            self.best, self.matches = (0, 0, 0), 0
            self.sample.clear()
            self.keys = KeyGroups(self.start + self.capacity + 1)
        self._note_header(header, unit, columns)
        for row in self._candidates(chain((first,), rows) if first else rows, text_rows):
            if len(row) > MAX_WIDTH:
                raise ValueError("Too many columns")
            self.scanned += 1
            found = _NO_MATCH if columns.only_header else columns.match(row, query)
            self.held_bindings.update(found.bound)
            if found.excluded:
                continue
            rank = found.rank
            # Rows are kept by key, the question's words their labels hold, so several names
            # of one column ("India Russian Federation") are alternatives: a longer name no
            # longer outranks a shorter one (FAOSTAT, 2026-11-30); "Austin city, San Jose
            # city" kept each key's rows already.
            if any(rank):
                self.best = max(self.best, rank)
                item = replace(row_item(name, header, row, columns, found), position=self.scanned)
                self.keys.add(found.words, rank, item)
                continue
            if rank < self.best or (not any(rank) and not columns.only_header):
                continue
            if rank > self.best:
                self.best, self.matches = rank, 0
                self.sample.clear()
            self.matches += 1
            item = replace(row_item(name, header, row, columns, found), position=self.scanned)
            if len(self.sample) < self.start + self.capacity:
                self.sample.append(item)
            elif not any(rank):
                # A column named without a row matches every row. Its first rows show the
                # values; decoding the rest of a large file would only count them.
                self.partial = True
                return

    def _note_header(self, header: Sequence[object], unit: str, columns: Columns) -> None:
        """The header a reply without rows shows: the asked columns', or the first sheet's."""
        if self.first_header and not columns.selected:
            return
        fields = columns.selected[:MAX_COLUMNS] or columns.projection([], MAX_COLUMNS)
        labels = [with_unit(header[i], unit) if i == 1 else header[i] for i in fields]
        self.first_header = table([labels])[: self.limit]

    def _note_bindings(self, columns: Columns) -> None:
        """What a sheet's bindings are, so the reply can say which no row holds."""
        self.implied.update(columns.implied)
        for binding in columns.bindings:
            self.seen.add(binding.label)
            if binding.strict:
                self.strict.add(binding.label)
            self.binding_words[binding.label] = frozenset(binding.values)
            self.conditions[binding.label] = binding.column

    def settle(self) -> None:
        """The kept rows, the names no row holds, and one heading for a sheet's rows."""
        held = [item.found for item in self.sample]
        if self.keys.groups:
            keys = kept_keys(self.keys.maximal(self.query.whole.split()), self._names())
            kept = [self.keys.groups[key] for key in keys]
            # KeyGroups reserves its last slot for the final match on overflow. The
            # extra slot keeps a full consecutive prefix available for actual paging.
            stop = self.start + self.capacity
            if self.query.file_order:
                ordered = merge(*(g.rows for g in kept), key=lambda item: item.position)
                self.sample = list(islice(ordered, stop))
            else:
                self.sample = alternate(kept, stop)
            self.matches = sum(group.count for group in kept)
            held = [item.found for group in kept for item in group.rows]
            if not self.start and len(kept) == 1 and not self.timed_out:
                self.last = kept[0].rows[-1]
        self.sample = self.sample[self.start :]
        if not self.column_only and not self.partial:
            # A value a binding names is said by the binding's own note: a row holds it in
            # its column ("City is Denver State is MA" has a Denver and an MA), or none does.
            named = (self.held_bindings | self.strict) & self.binding_words.keys()
            known = frozenset().union(*(self.binding_words[label] for label in named))
            known |= self._sheet_words()
            self.absent = unheld(self.query.source, held, frozenset(self.columns), known)
            if self.timed:
                self.absent_years = self._unheld_years(held)
        self.dated = tuple(sorted({text for item in self.sample for text in item.dated}))
        self.sample = aligned(self.sample)

    def _unheld_years(self, held: Iterable[frozenset[str]]) -> list[str]:
        """The years asked that no kept row is dated by and no column is named for.

        "2020 unemployment rate" on a file of 2005, 2010 and 2015 returned those years and
        said nothing of 2020 (recorded agent runs, 2026-12-23).
        """
        found = frozenset().union(self.columns, *held)
        bound = frozenset().union(*self.binding_words.values())
        ranged = {end for span in spans(self.query.source) for end in span}
        years = [word for word in self.query.whole.split() if _YEAR.fullmatch(word)]
        return [y for y in dict.fromkeys(years) if y not in found | bound | ranged]

    def result(self) -> str:
        """The reply: the asked columns, and those that give a value or tell the rows apart."""
        self.settle()
        text, shown = self._drawn()
        if not shown or self.column_only:
            return text
        if self.cut:
            cut, self.cut = self.cut, []
            if (wide := self._wider(asked))[1]:
                return wide[0]
            self.cut = cut
            return text
        more = values if any(item.catalog for item in self.sample) else differing
        # A complete list stays complete, and so do the rows of a question that names columns;
        # any other reply that is already cut may give up two rows in three for their values.
        spare = shown < self.matches - self.start and not lists_named(self.sample)
        for share in (1.0, 0.5, 0.25):
            fuller, rows = self._wider(more, share)
            if rows == shown or (spare and rows and 3 * rows >= shown):
                return fuller
        return text

    def _drawn(self) -> tuple[str, int]:
        """The rows with the columns the question names, and how many a table shows; 0 when the
        reply is complete as it is or shows none."""
        catalog = tuple(dict.fromkeys(name for item in self.sample for name in item.catalog))
        whole = self._whole() if catalog else ""
        if whole or (whole := self._asked() or ""):
            return whole, 0
        text, shown = self._fitted(self.sample, self.last, catalog)
        if shown:
            return text, shown
        if not self.matches and not self.named_column and not self.timed_out:
            return self.counts(0)[: self.limit], 0
        result = (self.counts(0) + "\n" + self.first_header)[: self.limit]
        if catalog and (addition := _discovery(catalog, self.limit - len(result) - 1)):
            return result + "\n" + addition, 0
        return result, 0

    def _wider(self, added: Added, share: float = 1.0) -> tuple[str, int]:
        """The same rows with the columns `added` names, and how many fit."""
        before = [*self.sample, *([self.last] if self.last else [])]
        items = widened(before, added, share)
        if items == before:
            return "", 0
        last = items.pop() if self.last else None
        left = dict.fromkeys(
            name for item in items for name in item.catalog if name not in map(str, item.header)
        )
        return self._fitted(items, last, (), _not_shown(tuple(left)) if left else "")

    def _fitted(
        self, items: Sequence[Match], tail: Match | None, catalog: tuple[str, ...], note: str = ""
    ) -> tuple[str, int]:
        """The longest prefix of the items that fits the reply, and its length.

        A row outranks the sentence on a year no row is dated in: where that sentence costs a
        row, it comes shorter, in the room of the hint on file types, or not at all.
        """
        said, self.absent_years = self.absent_years, []
        text, shown = self._prefix(items, tail, catalog, note)
        self.absent_years = said
        if not said:
            return text, shown
        for self.terse in (False, True):
            told, count = self._prefix(items, tail, catalog, note)
            if count >= shown and (_LAST_ROW in told or _LAST_ROW not in text):
                break
        else:
            told, count = text, shown
        self.terse = False
        return told, count

    def _prefix(
        self, items: Sequence[Match], tail: Match | None, catalog: tuple[str, ...], note: str
    ) -> tuple[str, int]:
        rows = [item.lines(unit=self.units.get(item.sheet, "")) for item in items]
        last = tail.lines(unit=self.units.get(tail.sheet, "")) if tail else None
        while rows:
            if page := self._page(rows, catalog, note=note):
                # Keep a last-match preview on the first page when it costs at most
                # two consecutive rows. A long last record must not empty the page.
                if last and len(rows) < self.matches:
                    for count in range(len(rows), max(0, len(rows) - 3), -1):
                        if preview := self._page(rows[:count], catalog, last, note=note):
                            return preview, count
                return page, len(rows)
            rows.pop()
        return "", 0

    def _page(
        self,
        rows: list[tuple[str, str]],
        catalog: tuple[str, ...],
        last: tuple[str, str] | None = None,
        *,
        note: str = "",
    ) -> str:
        lines, previous = [self.counts(len(rows), int(last is not None))], ""
        for heading, body in rows:
            if previous != heading:
                lines.append(heading)
            lines.append(body)
            previous = heading
        if last:
            heading, body = last
            lines.append(_LAST_ROW)
            if previous != heading:
                lines.append(heading)
            lines.append(body)
        if note:
            lines.append(note)
        result = "\n".join(lines)
        if catalog:
            addition = _discovery(catalog, self.limit - len(result) - 1)
            if addition and (len(rows) <= 2 or len(result) <= self.limit // 2):
                return result + "\n" + addition
            return ""
        return result if len(result) <= self.limit else ""

    def _whole(self) -> str:
        """A few matched rows with every column, when no column was named and they fit."""
        if not 0 < self.matches <= FEW_ROWS or not all(item.whole for item in self.sample):
            return ""
        if any(len(item.whole[0]) > MAX_COLUMNS for item in self.sample if item.whole):
            return self._records()
        lines, previous = [self.counts(len(self.sample))], ""
        for item in self.sample:
            heading, body = item.lines(whole=True, unit=self.units.get(item.sheet, ""))
            if previous != heading:
                lines.append(heading)
            lines.append(body)
            previous = heading
        text = "\n".join(lines)
        return text if len(text) <= self.limit else ""

    def _records(self, columns: Callable[[Match], Iterable[int]] | None = None) -> str:
        """Rows too wide for a table as `column: value` lines, their empty cells left out.

        A county's childcare row matched alone and came back with its five key columns and
        "No measure column named": the 14-column table was over the 12 a table shows, and
        the panel agent spent its remaining turns (2026-11-30 hard-task panel).
        """
        lines = [self.counts(len(self.sample))]
        for number, item in enumerate(self.sample, self.start + 1):
            assert item.whole is not None
            header, cells = item.whole
            shown = columns(item) if columns else range(len(header))
            lines.append(f"Row {number}" + (f", {item.sheet}" if item.sheet else "") + ":")
            lines.extend(
                f"{cell(header[i])}: {cell(cells[i])}"
                for i in shown
                if i < len(cells) and cell(cells[i])
            )
        text = "\n".join(lines)
        return text if len(text) <= self.limit else ""

    def _asked(self) -> str:
        """A reply that holds every asked column a table could not; "" when none was cut.

        A few rows come as lines of their drawn and asked columns; otherwise a line names
        the asked columns left out, which used to go without a word (FAOSTAT Y2020-Y2022).
        """
        cut = [i for item in self.sample for i in item.left_out]
        if not cut:
            return ""
        rows = [item for item in self.sample if item.whole is not None]
        if 0 < self.matches <= FEW_ROWS and len(rows) == len(self.sample):
            lines = self._records(lambda item: sorted({*item.chosen, *item.asked}))
            if lines:
                return lines
        names = {cell(item.whole[0][i]) for item in rows for i in item.left_out if item.whole}
        names |= {str(i) for item in self.sample if item.whole is None for i in item.left_out}
        self.cut = sorted(names)
        return ""

    def notes(self) -> list[str]:
        """How the question was read where that differs from what it asked, one sentence each.

        The inline reply and a save's reply carry the same sentences: a save that reported
        only the rows would count a relaxed reading as a match (2026-12-19 review).
        """
        found = []
        if self.sheets:
            found.append(
                f"Only sheet {', '.join(self.sheets)}, as asked; {self.others} not searched."
            )
        if self.dated:
            more = f" and {len(self.dated) - 3} more" if len(self.dated) > 3 else ""
            found.append(f"Matched by date: {', '.join(self.dated[:3])}{more}.")
        found += [f"No row names: {key}." for key in self.absent]
        if self.absent_years and self.matches:
            lead = "None dated" if self.terse else "No matched row is dated"
            found.append(f"{lead} {', '.join(self.absent_years)}.")
        found += [f"No row has {label}." for label in sorted(self.strict - self.held_bindings)]
        found += [
            f"No row has {label}; its words were read as row values." for label in self.unbound
        ]
        return found + self._together()

    def _together(self) -> list[str]:
        """Say that no row has all the conditions when each has rows of its own."""
        if self.matches or self.timed_out or self.partial:
            return []
        held: dict[int, list[str]] = {}
        for label, column in self.conditions.items():
            if label in self.held_bindings:
                held.setdefault(column, []).append(label)
        columns = set(self.conditions.values())
        if len(columns) < 2 or set(held) != columns:
            return []
        # Conditions on one column are alternatives: any one of them is enough.
        parts = [
            f"({' or '.join(labels)})" if len(labels) > 1 else labels[0] for labels in held.values()
        ]
        last = parts.pop()
        lead = "both " if len(parts) == 1 else "all of "
        return [f"No row satisfies {lead}{', '.join(parts)} and {last}."]

    def counts(self, shown: int, tails: int = 0) -> str:
        note = "".join(f" {text}" for text in self.notes())
        if shown and any(item.more for item in self.sample):
            note += " Each asked year column is a line."
        if shown and self.cut:
            note += f" Asked columns not shown, over the {MAX_COLUMNS} a table holds: "
            note += ", ".join(self.cut) + "."
        if shown and self.query.file_order:
            note += " Matches in file order."
        return self._counts(shown, tails) + note

    def _counts(self, shown: int, tails: int = 0) -> str:
        if self.timed_out:
            # A query with no row label makes every row a candidate, and a large file cannot
            # be decoded whole inside one read.
            step = "Allow more scan time for a complete count."
            if not self.best[0]:
                step += " Add a row label if the query has none."
            return (
                f"Rows: {self.matches:,} matched so far; the scan stopped at the time limit. {step}"
            )
        if not self.matches:
            step = (
                "Try a different row value."
                if self.named_column
                else ("Use a row value from the file or an exact column name.")
            )
            return f"Rows: 0 matched. {step}"
        if self.partial:
            if self.start:
                span = f"rows {self.start + 1:,}-{self.start + shown:,}" if shown else "no rows"
                step = (
                    f"Next rows: offset={self.start + shown} with the same query."
                    if shown
                    else "Increase max_chars."
                )
                return f"Rows: {span} shown, the rest not scanned. {step}"
            return (
                f"Rows: first {shown} shown, the rest not scanned. Add row values to select a row."
            )
        return self._page_counts(shown, tails)

    def _page_counts(self, shown: int, extra: int) -> str:
        end = self.start + shown
        rest = max(0, self.matches - end)
        if self.start >= self.matches:
            return f"Rows: {self.matches:,} matched. offset={self.start} is past the last match."
        if self.start and not shown:
            return f"Rows: {self.matches:,} matched. Increase max_chars to show row {end + 1:,}."
        if self.start:
            text = (
                f"Rows: {self.matches:,} matched · rows {self.start + 1:,}-{self.start + shown:,} "
                f"shown · {rest:,} after them."
            )
        else:
            text = f"Rows: {self.matches:,} matched · {rest - extra:,} omitted."
        if rest and shown:
            # The 77 rows of a county came twelve at a time with no way to the rest; the
            # caller tried to save the workbook (Caltrans truck counts, 2026-11-30).
            text += f" Next rows: offset={end} with the same query, or a larger max_chars"
            if self.can_export:
                text += "; save_to (CLI -o) with this query writes every matched row"
                text += "" if self.terse else " (CSV for a .csv path)"
            text += "."
        return text


def _not_shown(names: tuple[str, ...]) -> str:
    """Columns a reply that shows some values leaves out, a few by name."""
    listed: list[str] = []
    for name in names:
        if len(", ".join([*listed, name])) > _NAMES_LEFT:
            break
        listed.append(name)
    left = len(names) - len(listed)
    text = "Columns not shown: " + ", ".join(listed) + (f" ({left} more)" if left else "")
    return text + ". Add a column's name to the query to show it."


def _discovery(names: tuple[str, ...], room: int) -> str:
    # Say to keep the row: told only to "use a column name", a caller sent the name alone.
    prefix = (
        "No measure column named. Repeat this query with one exact column name added. Columns: "
    )
    labels: list[str] = []
    used = len(prefix) + len(f" ({len(names)} more omitted)")
    for name in names:
        if used + len(name) + 2 > room:
            continue
        labels.append(name)
        used += len(name) + 2
    left = len(names) - len(labels)
    # The count follows the list, so the listed names cannot be read as the omitted ones.
    message = prefix + ", ".join(labels) + (f" ({left} more omitted)" if left else "")
    return message if labels and len(message) <= room else ""
