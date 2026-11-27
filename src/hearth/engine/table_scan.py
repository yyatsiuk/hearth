"""Scan a disk-backed table in a killable worker, retaining only the best matching rows."""

import csv
import json
import math
import sys
import time
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from itertools import chain
from pathlib import Path
from zipfile import is_zipfile

from hearth.engine.office import table
from hearth.engine.table_query import Columns, Query, RowMatch
from hearth.keyed_rows import KeyGroups, alternate, missing, names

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
    # Every column of a row no wider than MAX_COLUMNS, and the question's words it holds.
    whole: tuple[tuple[object, ...], tuple[object, ...]] | None = None
    found: frozenset[str] = frozenset()

    def lines(self, *, whole: bool = False) -> tuple[str, str]:
        header, cells = self.whole if whole and self.whole else (self.header, self.cells)
        heading, _, body = table([header, cells]).rpartition("\n")
        return (f"{self.sheet}\n{heading}" if self.sheet else heading), body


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

    def expired(self) -> bool:
        """Past the scan's own limit: stop with what was found, not be killed with nothing."""
        if time.monotonic() >= self.stop_at:
            self.timed_out = True
        return self.timed_out

    def scan(self, name: str, rows: Iterator[Sequence[object]]) -> None:
        header = next((row for row in rows if any(v not in (None, "") for v in row)), ())
        if not header:
            return
        if len(header) > MAX_WIDTH:
            raise ValueError("Too many columns")
        first = next((row for row in rows if any(v not in (None, "") for v in row)), ())
        columns = Columns.infer(header, first, self.query)
        self.columns.update(word for value in header for word in str(value).casefold().split())
        self.named_column |= bool(columns.selected)
        # A named column takes precedence over a row mentioning its name on another sheet.
        if self.column_only and not columns.only_header:
            return
        if columns.only_header and not self.column_only:
            self.column_only = True
            self.best, self.matches = (0, 0, 0), 0
            self.sample.clear()
        if not self.first_header or columns.selected:
            fields = columns.selected[:MAX_COLUMNS] or columns.projection([], MAX_COLUMNS)
            self.first_header = table([[header[i] for i in fields]])[: self.limit]
        for n, row in enumerate(chain((first,), rows) if first else rows):
            if len(row) > MAX_WIDTH:
                raise ValueError("Too many columns")
            if n % 256 == 0 and self.expired():
                return
            found = _NO_MATCH if columns.only_header else columns.match(row, self.query)
            rank = found.rank
            # A question in several parts ("Austin city, San Jose city") keeps each key's rows.
            if len(self.query.parts) > 1 and any(rank):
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
            wanted = names(self.query.parts, frozenset(self.columns))
            kept = self.keys.kept(self.query.whole.split(), wanted)
            self.sample = alternate(kept, MAX_ROWS)
            self.matches = sum(group.count for group in kept)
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
        lines, previous = [self.counts(len(self.sample))], ""
        for heading, body in (item.lines(whole=True) for item in self.sample):
            if previous != heading:
                lines.append(heading)
            lines.append(body)
            previous = heading
        text = "\n".join(lines)
        return text if len(text) <= self.limit else ""

    def counts(self, shown: int) -> str:
        note = "".join(f" No row matched: {key}." for key in self.absent)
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
    chosen = columns.projection(found.indices, MAX_COLUMNS)
    cells = tuple(row[i] if i < len(row) else None for i in range(len(header)))
    return Match(
        name,
        tuple(header[i] for i in chosen),
        tuple(cells[i] for i in chosen),
        columns.catalog,
        (tuple(header), cells) if len(header) <= MAX_COLUMNS else None,
        found.found,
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


def _scan_csv(path: Path, query: Query, limit: int, encoding: str, stop_at: float) -> str:
    selection = Selection(query, limit, stop_at=stop_at)
    with path.open(encoding=encoding, newline="") as source:
        sample = source.read(8192)
        if "\x00" in sample or sample.lstrip().startswith("<"):
            raise ValueError("Expected delimited text")
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",\t;|")
        except csv.Error:
            dialect = csv.excel
        source.seek(0)
        reader = csv.reader(source, dialect, strict=True)
        selection.scan("", reader)
    return selection.result()


def scan(
    path: Path,
    query: str,
    limit: int,
    encoding: str = "utf-8-sig",
    budget_s: float | None = None,
) -> str:
    parsed = Query.parse(query)
    stop_at = math.inf if budget_s is None else time.monotonic() + budget_s
    if not is_zipfile(path):
        try:
            return _scan_csv(path, parsed, limit, encoding, stop_at)
        except UnicodeDecodeError:
            if encoding != "utf-8-sig":
                raise
            # Legacy spreadsheet exports can omit a charset. Restart so all rows use one codec.
            return _scan_csv(path, parsed, limit, "cp1252", stop_at)
    from hearth.engine.table_xlsx import sheets  # noqa: PLC0415 - XLSX worker only

    selection = Selection(parsed, limit, stop_at=stop_at)
    for name, rows in sheets(path, parsed, lambda: selection.best[0], selection.expired):
        selection.scan(name, iter(rows))
        if selection.partial or selection.timed_out:
            break
    return selection.result()


if __name__ == "__main__":
    query, limit, encoding, budget = json.load(sys.stdin)
    sys.stdout.write(scan(Path(sys.argv[1]), query, limit, encoding, budget))
