"""Scan a disk-backed table in a killable worker, retaining only the best matching rows."""

import csv
import gzip
import io
import json
import math
import sys
import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import IO, cast

from hearth.engine.table.archive import file_note, gzipped, layout, member_stream
from hearth.engine.table.query import Query
from hearth.engine.table.selection import Selection

__all__ = ["Opener", "Scan", "Selection", "scan", "select", "select_bound"]

type Opener = Callable[[], AbstractContextManager[IO[bytes]]]


def _dialect(opened: Opener, encoding: str) -> type[csv.Dialect] | csv.Dialect:
    with opened() as raw, io.TextIOWrapper(raw, encoding=encoding, newline="") as source:
        sample = source.read(8192)
    if "\x00" in sample or sample.lstrip().startswith("<"):
        raise ValueError("Expected delimited text")
    try:
        return csv.Sniffer().sniff(sample, delimiters=",\t;|")
    except csv.Error:
        return csv.excel


def _scan_csv(opened: Opener, selection: Selection, encoding: str) -> Selection:
    dialect = _dialect(opened, encoding)
    with opened() as raw, io.TextIOWrapper(raw, encoding=encoding, newline="") as source:
        selection.scan("", csv.reader(source, dialect, strict=True), text_rows=True)
    return selection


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
    if gzipped(path):
        # A GzipFile reads like any binary file; typeshed types it apart from IO[bytes].
        return lambda: cast(AbstractContextManager[IO[bytes]], gzip.open(path, "rb"))
    return lambda: path.open("rb")


def _with_note(note: str, body: str) -> str:
    return f"{note}\n{body}" if note else body


@dataclass(frozen=True, slots=True)
class Scan:
    """How one scan runs: the rows to skip and keep, and when to stop."""

    start: int = 0
    capacity: int = 0
    stop_at: float = math.inf


def select(
    path: Path,
    parsed: Query,
    limit: int,
    encoding: str,
    plan: Scan,
    dropped: frozenset[str] = frozenset(),
    *,
    implicit: bool = False,
) -> Selection:
    """The file's matching rows, every sheet scanned once."""
    workbook, archive = layout(path)

    def fresh() -> Selection:
        return Selection(
            parsed,
            limit,
            stop_at=plan.stop_at,
            start=plan.start,
            capacity=plan.capacity,
            dropped=dropped,
            implicit=implicit,
        )

    if not workbook:
        opened = _opener(path, archive.member.filename if archive else None)
        return _delimited(lambda codec: _scan_csv(opened, fresh(), codec), encoding)
    from hearth.engine.table.xlsx import sheets  # noqa: PLC0415 - XLSX worker only

    selection = fresh()
    for name, rows in sheets(path, parsed, selection.cannot_hold, selection.expired):
        selection.scan(name, iter(rows))
        if selection.partial or selection.timed_out:
            break
    return selection


def _found(selection: Selection) -> bool:
    return bool(selection.matches or selection.keys.groups or selection.timed_out)


def _unbound(labels: frozenset[str], read: Selection) -> list[str]:
    """Bindings whose value no row holds even as a loose word: "RTE 999"."""
    rows = [*read.sample, *(item for group in read.keys.groups.values() for item in group.rows)]
    held = frozenset().union(*(item.found for item in rows))
    return sorted(label for label in labels if not set(label.casefold().split()[1:]) & held)


def select_bound(path: Path, parsed: Query, limit: int, encoding: str, plan: Scan) -> Selection:
    """Rows with the question's bindings; again without those no row held, if none matched.

    "TOT_TRK_AADT QZ" names a numeric column followed by a county: no row's TOT_TRK_AADT
    is QZ, so the words are read as row values in a second scan. A bare number before a
    column name ("50 Rank") binds only in a last scan, when neither reading found a row, so
    a question that already finds its rows (a year before a measure) keeps its answer.
    """
    first = select(path, parsed, limit, encoding, plan)
    dead = frozenset(first.seen - first.held_bindings)
    if _found(first):
        return first
    again = select(path, parsed, limit, encoding, plan, dropped=dead) if dead else first
    if _found(again):
        again.unbound = _unbound(dead, again)
        return again
    if not again.implied:
        again.unbound = _unbound(dead, again)
        return again
    last = select(path, parsed, limit, encoding, plan, dropped=dead, implicit=True)
    held = frozenset(last.seen - last.held_bindings)
    result = last if _found(last) else again
    result.unbound = _unbound(dead | held, result)
    return result


def scan(
    path: Path,
    query: str,
    limit: int,
    encoding: str = "utf-8-sig",
    budget_s: float | None = None,
    start: int = 0,
    *,
    can_export: bool = True,
) -> str:
    parsed = Query.parse(query)
    stop_at = math.inf if budget_s is None else time.monotonic() + budget_s
    _, archive = layout(path)
    note = file_note(path, archive, limit // 3)
    room = limit - len(note) - 1 if note else limit
    selection = select_bound(path, parsed, room, encoding, Scan(start, stop_at=stop_at))
    selection.can_export = can_export
    return _with_note(note, selection.result())


if __name__ == "__main__":
    # Bytes, not text: through a pipe Windows would use the ANSI code page both ways.
    query, limit, encoding, budget, start, export, can_export = json.loads(sys.stdin.buffer.read())
    if export:
        from hearth.engine.table.export import export_rows

        reply = export_rows(Path(sys.argv[1]), query, encoding, budget, *export)
    elif query:
        reply = scan(
            Path(sys.argv[1]), query, limit, encoding, budget, start, can_export=can_export
        )
    else:
        from hearth.engine.table.preview import preview

        reply = preview(Path(sys.argv[1]), limit, encoding)
    sys.stdout.buffer.write(reply.encode())
