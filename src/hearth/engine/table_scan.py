"""Scan a disk-backed table in a killable worker, retaining only the best matching rows."""

import csv
import io
import json
import math
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from functools import cached_property, partial
from itertools import chain
from pathlib import Path
from typing import IO

from hearth.engine.office import cell, table
from hearth.engine.table_archive import file_note, layout, member_stream
from hearth.engine.table_header import split_header
from hearth.engine.table_query import Columns, Query, RowMatch, year_column
from hearth.keyed_rows import KeyGroups, alternate, missing, names, words

type Opener = Callable[[], AbstractContextManager[IO[bytes]]]

MAX_ROWS = 12
MAX_COLUMNS = 12
MAX_WIDTH = 16384  # Excel's physical column limit.
# This many matched rows show every column instead of asking for a column name: DOR's
# Seattle row came without its three rates, and a second call was needed (2026-11-26).
FEW_ROWS = 5
_NO_MATCH = RowMatch((0, 0, 0), [], frozenset(), frozenset())


@dataclass(frozen=True, slots=True)
class Match:
    sheet: str
    header: tuple[object, ...]
    cells: tuple[object, ...]
    catalog: tuple[str, ...]
    # Every column of the row, and the question's words it holds.
    whole: tuple[tuple[object, ...], tuple[object, ...]] | None = None
    found: frozenset[str] = frozenset()
    more: tuple[tuple[object, ...], ...] = ()  # a wide row's further asked years

    def lines(self, *, whole: bool = False) -> tuple[str, str]:
        if whole and self.whole:
            header, rows = self.whole[0], [self.whole[1]]
        else:
            header, rows = self.header, [self.cells, *self.more]
        top, rule, *body = table([header, *rows]).split("\n")
        heading = f"{top}\n{rule}"
        return (f"{self.sheet}\n{heading}" if self.sheet else heading), "\n".join(body)


@dataclass
class Selection:
    query: Query
    limit: int
    best: tuple[int, int, int] = (0, 0, 0)
    matches: int = 0
    sample: list[Match] = field(default_factory=list)
    first_header: str = ""
    partial: bool = False
    named_column: bool = False
    column_only: bool = False
    stop_at: float = math.inf
    timed_out: bool = False
    keys: KeyGroups[Match] = field(default_factory=lambda: KeyGroups(MAX_ROWS))
    columns: set[str] = field(default_factory=set)
    absent: list[str] = field(default_factory=list)
    wanted: list[frozenset[str]] = field(default_factory=list)  # each part's names

    @cached_property
    def words(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(self.query.whole.split()))

    def expired(self) -> bool:
        """Past the scan's own limit: stop with what was found, not be killed with nothing."""
        if time.monotonic() >= self.stop_at:
            self.timed_out = True
        return self.timed_out

    def _names(self) -> list[frozenset[str]]:
        """Each part's names, which a kept row must hold; none for a question in one part.

        Without commas the capitalised words can be several names of one column, any of
        which a row may hold: "Korea Mexico Germany 2023 hours" is three countries.
        """
        if len(self.query.parts) <= 1:
            return []
        return names(self.query.parts, frozenset(self.columns))

    def cannot_hold(self, present: frozenset[str]) -> bool:
        """A row whose label words are among `present` cannot be kept.

        Rows are kept by the question's words their labels hold: a row whose words are all
        within another row's goes (keyed_rows.py). So a row that can hold no more than a
        subset of a key already found is skipped before its cells are matched.
        """
        return any(present < key for key in self.keys.groups)

    def cannot_rank(self, row: Sequence[str]) -> bool:
        """A text row that cannot be kept, judged from the question's words in its text.

        Every word of a matched label is in the row's text, so those words bound the row's
        key. Matching each cell cost 6 µs a row: FAOSTAT's 520 MiB production file (4.2
        million rows) took 28 s to scan, past a read's budget (2026-11-30).
        """
        if not self.keys.groups:
            return False
        text = "\x1f".join(row).casefold()
        # A question in parts keeps only rows holding one part's names.
        if self.wanted and not any(all(w in text for w in key) for key in self.wanted):
            return True
        return self.cannot_hold(frozenset(word for word in self.words if word in text))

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
        header, rows = split_header(rows)
        if not header:
            return
        if len(header) > MAX_WIDTH:
            raise ValueError("Too many columns")
        first = next((row for row in rows if any(v not in (None, "") for v in row)), ())
        columns = Columns.infer(header, first, self.query)
        # The punctuation in "Total Population, as of 1 July" took "population" for a row name.
        self.columns.update(word for value in header for word in words(str(value)))
        self.wanted = self._names()
        self.named_column |= bool(columns.selected)
        # A named column takes precedence over a row mentioning its name on another sheet.
        if self.column_only and not columns.only_header:
            return
        if columns.only_header and not self.column_only:
            self.column_only = True
            self.best, self.matches = (0, 0, 0), 0
            self.sample.clear()
            self.keys = KeyGroups(MAX_ROWS)
        if not self.first_header or columns.selected:
            fields = columns.selected[:MAX_COLUMNS] or columns.projection([], MAX_COLUMNS)
            self.first_header = table([[header[i] for i in fields]])[: self.limit]
        for row in self._candidates(chain((first,), rows) if first else rows, text_rows):
            if len(row) > MAX_WIDTH:
                raise ValueError("Too many columns")
            found = _NO_MATCH if columns.only_header else columns.match(row, self.query)
            rank = found.rank
            # Rows are kept by key, the question's words their labels hold, so several names
            # of one column ("India Russian Federation") are alternatives: a longer name no
            # longer outranks a shorter one (FAOSTAT, 2026-11-30); "Austin city, San Jose
            # city" kept each key's rows already.
            if any(rank):
                self.best = max(self.best, rank)
                self.keys.add(found.words, rank, _item(name, header, row, columns, found))
                continue
            if rank < self.best or (not any(rank) and not columns.only_header):
                continue
            if rank > self.best:
                self.best, self.matches = rank, 0
                self.sample.clear()
            self.matches += 1
            item = _item(name, header, row, columns, found)
            if len(self.sample) < MAX_ROWS:
                self.sample.append(item)
            elif not any(rank):
                # A column named without a row matches every row. Its first rows show the
                # values; decoding the rest of a large file would only count them.
                self.partial = True
                return
            else:
                self.sample[-1] = item

    def result(self) -> str:
        if self.keys.groups:
            kept = self.keys.kept(self.query.whole.split(), self._names())
            self.sample = alternate(kept, MAX_ROWS)
            self.matches = sum(group.count for group in kept)
            if len(self.query.parts) > 1:
                found = (item.found for group in kept for item in group.rows)
                self.absent = missing(self.query.parts, found, frozenset(self.columns))
        catalog = tuple(dict.fromkeys(name for item in self.sample for name in item.catalog))
        if catalog and (whole := self._whole()):
            return whole
        rows = [item.lines() for item in self.sample]
        while rows:
            lines, previous = [self.counts(len(rows))], ""
            for heading, body in rows:
                if previous != heading:
                    lines.append(heading)
                lines.append(body)
                previous = heading
            result = "\n".join(lines)
            if catalog:
                addition = _discovery(catalog, self.limit - len(result) - 1)
                if addition and (len(rows) <= 2 or len(result) <= self.limit // 2):
                    return result + "\n" + addition
            if len(result) <= self.limit and not catalog:
                return result
            rows.pop(-2 if len(rows) > 1 else -1)
        if not self.matches and not self.named_column and not self.timed_out:
            return self.counts(0)[: self.limit]
        result = (self.counts(0) + "\n" + self.first_header)[: self.limit]
        if catalog and (addition := _discovery(catalog, self.limit - len(result) - 1)):
            return result + "\n" + addition
        return result

    def _whole(self) -> str:
        """A few matched rows with every column, when no column was named and they fit."""
        if not 0 < self.matches <= FEW_ROWS or not all(item.whole for item in self.sample):
            return ""
        if any(len(item.whole[0]) > MAX_COLUMNS for item in self.sample if item.whole):
            return self._records()
        lines, previous = [self.counts(len(self.sample))], ""
        for heading, body in (item.lines(whole=True) for item in self.sample):
            if previous != heading:
                lines.append(heading)
            lines.append(body)
            previous = heading
        text = "\n".join(lines)
        return text if len(text) <= self.limit else ""

    def _records(self) -> str:
        """Rows too wide for a table as `column: value` lines, their empty cells left out.

        A county's childcare row matched alone and came back with its five key columns and
        "No measure column named": the 14-column table was over the 12 a table shows, and
        the panel agent spent its remaining turns (2026-11-30 hard-task panel).
        """
        lines = [self.counts(len(self.sample))]
        for number, item in enumerate(self.sample, 1):
            assert item.whole is not None
            header, cells = item.whole
            lines.append(f"Row {number}" + (f", {item.sheet}" if item.sheet else "") + ":")
            lines.extend(
                f"{cell(name)}: {cell(value)}"
                for name, value in zip(header, cells, strict=False)
                if cell(value)
            )
        text = "\n".join(lines)
        return text if len(text) <= self.limit else ""

    def counts(self, shown: int) -> str:
        note = "".join(f" No row names: {key}." for key in self.absent)
        if shown and any(item.more for item in self.sample):
            note += " Each asked year column is a line."
        return self._counts(shown) + note

    def _counts(self, shown: int) -> str:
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
            return (
                f"Rows: first {shown} shown, the rest not scanned. Add row values to select a row."
            )
        return f"Rows: {self.matches:,} matched · {self.matches - shown:,} omitted."


def _item(
    name: str, header: Sequence[object], row: Sequence[object], columns: Columns, found: RowMatch
) -> Match:
    cells = tuple(row[i] if i < len(row) else None for i in range(len(header)))
    if columns.periods:
        return _by_year(name, header, cells, columns, found)
    chosen = columns.projection(found.indices, MAX_COLUMNS, row=cells)
    return Match(
        name,
        tuple(header[i] for i in chosen),
        tuple(cells[i] for i in chosen),
        columns.catalog,
        (tuple(header), cells),
        found.found,
    )


def _by_year(
    name: str,
    header: Sequence[object],
    cells: tuple[object, ...],
    columns: Columns,
    found: RowMatch,
) -> Match:
    """A wide row's asked year columns, one line each, beside its labels and unit.

    FAOSTAT's regional files hold one row per country, item and element with a column per
    year: Brazil's green coffee exports for 2015-2022 are one row and eight columns.
    """
    chosen = columns.projection(found.indices, MAX_COLUMNS - 2, periods=False, row=cells)
    labels = tuple(cells[i] for i in chosen)
    lines = [(*labels, year_column(header[p]), cells[p]) for p in columns.periods]
    return Match(
        name,
        (*(header[i] for i in chosen), "Year", "Value"),
        lines[0],
        columns.catalog,
        None,
        found.found,
        tuple(lines[1:]),
    )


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


def _dialect(opened: Opener, encoding: str) -> type[csv.Dialect] | csv.Dialect:
    with opened() as raw, io.TextIOWrapper(raw, encoding=encoding, newline="") as source:
        sample = source.read(8192)
    if "\x00" in sample or sample.lstrip().startswith("<"):
        raise ValueError("Expected delimited text")
    try:
        return csv.Sniffer().sniff(sample, delimiters=",\t;|")
    except csv.Error:
        return csv.excel


def _scan_csv(opened: Opener, query: Query, limit: int, encoding: str, stop_at: float) -> str:
    selection = Selection(query, limit, stop_at=stop_at)
    dialect = _dialect(opened, encoding)
    with opened() as raw, io.TextIOWrapper(raw, encoding=encoding, newline="") as source:
        selection.scan("", csv.reader(source, dialect, strict=True), text_rows=True)
    return selection.result()


def _delimited[T](read: Callable[[str], T], encoding: str) -> T:
    try:
        return read(encoding)
    except UnicodeDecodeError:
        if encoding != "utf-8-sig":
            raise
        # Legacy spreadsheet exports can omit a charset. Restart so all rows use one codec.
        return read("cp1252")


def _opener(path: Path, member: str | None) -> Opener:
    if member:
        return partial(member_stream, path, member)
    return lambda: path.open("rb")


def _with_note(note: str, body: str) -> str:
    return f"{note}\n{body}" if note else body


def scan(
    path: Path,
    query: str,
    limit: int,
    encoding: str = "utf-8-sig",
    budget_s: float | None = None,
) -> str:
    parsed = Query.parse(query)
    stop_at = math.inf if budget_s is None else time.monotonic() + budget_s
    workbook, archive = layout(path)
    note = file_note(path, archive, limit // 3)
    room = limit - len(note) - 1 if note else limit
    if not workbook:
        opened = _opener(path, archive.member.filename if archive else None)
        body = _delimited(lambda codec: _scan_csv(opened, parsed, room, codec, stop_at), encoding)
        return _with_note(note, body)
    from hearth.engine.table_xlsx import sheets  # noqa: PLC0415 - XLSX worker only

    selection = Selection(parsed, room, stop_at=stop_at)
    for name, rows in sheets(path, parsed, selection.cannot_hold, selection.expired):
        selection.scan(name, iter(rows))
        if selection.partial or selection.timed_out:
            break
    return _with_note(note, selection.result())


if __name__ == "__main__":
    query, limit, encoding, budget = json.load(sys.stdin)
    if query:
        sys.stdout.write(scan(Path(sys.argv[1]), query, limit, encoding, budget))
    else:
        from hearth.engine.table_preview import preview

        sys.stdout.write(preview(Path(sys.argv[1]), limit, encoding))
