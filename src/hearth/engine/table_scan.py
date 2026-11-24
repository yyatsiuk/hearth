"""Scan a disk-backed table in a killable worker, retaining only the best matching rows."""

import csv
import json
import sys
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from zipfile import is_zipfile

from hearth.engine.office import table

MAX_ROWS = 12
MAX_COLUMNS = 12
MAX_WIDTH = 16384  # Excel's physical column limit.


def _phrases(query: str) -> set[str]:
    words = query.casefold().split()[:64]
    return {
        " ".join(words[i:j]).strip(',"`')
        for i in range(len(words))
        for j in range(i + 1, min(i + 12, len(words)) + 1)
    }


def _columns(names: list[str], phrases: set[str]) -> list[int]:
    selected = [i for i, key in enumerate(names) if key and key in phrases]
    if selected:
        return selected
    # Exported tables often abbreviate a family of columns with the same prefix.
    prefixes = tuple(p for p in phrases if len(p) >= 3 and p.isalnum())
    return [i for i, key in enumerate(names) if key.startswith(prefixes)]


@dataclass(frozen=True, slots=True)
class Match:
    sheet: str
    header: tuple[object, ...]
    cells: tuple[object, ...]

    def lines(self) -> tuple[str, str]:
        heading, _, body = table([self.header, self.cells]).rpartition("\n")
        return (f"{self.sheet}\n{heading}" if self.sheet else heading), body


@dataclass
class Selection:
    phrases: set[str]
    limit: int
    query: str = ""
    best: tuple[int, int, int] = (0, 0, 0)
    matches: int = 0
    sample: list[Match] = field(default_factory=list)
    first_header: str = ""

    def scan(self, name: str, rows: Iterator[Sequence[object]]) -> None:
        header = next((row for row in rows if any(v is not None and v != "" for v in row)), ())
        if not header:
            return
        if len(header) > MAX_WIDTH:
            raise ValueError("Too many columns")
        names = [str(v).casefold() if v is not None else "" for v in header]
        selected = _columns(names, self.phrases)
        # Tied rows in a time series need their period to identify the measurement.
        periods = [
            i for i, key in enumerate(names) if key.endswith(("year", "date", "period", "time"))
        ]
        only_columns = self.query in names
        if not self.first_header or selected:
            fields = (
                [header[i] for i in selected[:MAX_COLUMNS]] if selected else header[:MAX_COLUMNS]
            )
            self.first_header = table([fields])[: self.limit]
        for row in rows:
            if len(row) > MAX_WIDTH:
                raise ValueError("Too many columns")
            hits = [
                (i, value)
                for i, cell in enumerate(row)
                if (value := str(cell).casefold()) in self.phrases and cell is not None
            ]
            if not hits and not only_columns:
                continue
            values = {value for _, value in hits}
            labels = {
                value
                for i, value in hits
                if isinstance(row[i], str) and any(c.isalpha() for c in value)
            }
            rank = (len(labels), len(values), sum(map(len, values)))
            if rank < self.best:
                continue
            if rank > self.best:
                self.best, self.matches = rank, 0
                self.sample.clear()
            self.matches += 1
            # Keep the requested column even if many other cells repeat a selector.
            selectors = [i for i, _ in hits if i < len(header)]
            context = [] if selected else list(range(min(MAX_COLUMNS, len(header))))
            cols = sorted(
                list(dict.fromkeys([*selected, *selectors, *periods, *context]))[:MAX_COLUMNS]
            )
            item = Match(
                name,
                tuple(header[i] for i in cols),
                tuple(row[i] if i < len(row) else None for i in cols),
            )
            if len(self.sample) < MAX_ROWS:
                self.sample.append(item)
            else:
                self.sample[-1] = item

    def result(self) -> str:
        rows = [item.lines() for item in self.sample]
        while rows:
            lines, previous = [self.counts(len(rows))], ""
            for heading, body in rows:
                if previous != heading:
                    lines.append(heading)
                lines.append(body)
                previous = heading
            result = "\n".join(lines)
            if len(result) <= self.limit:
                return result
            # Keep both ends of a series when the row or character budget omits its middle.
            rows.pop(-2 if len(rows) > 1 else -1)
        return (self.counts(0) + "\n" + self.first_header)[: self.limit]

    def counts(self, shown: int) -> str:
        return f"Rows: {self.matches:,} matched · {self.matches - shown:,} omitted."


def scan(path: Path, query: str, limit: int, encoding: str = "utf-8-sig") -> str:
    selection = Selection(_phrases(query), limit, query.strip().casefold())
    if is_zipfile(path):
        from hearth.engine.table_xlsx import sheets  # noqa: PLC0415 - XLSX worker only

        for name, rows in sheets(path, selection.phrases, lambda: selection.best[0]):
            selection.scan(name, iter(rows))
    else:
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


if __name__ == "__main__":
    query, limit, encoding = json.load(sys.stdin)
    sys.stdout.write(scan(Path(sys.argv[1]), query, limit, encoding))
