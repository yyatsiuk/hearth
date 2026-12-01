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

from hearth.caller import replying
from hearth.engine.table_archive import file_note, gzipped, layout, member_stream
from hearth.engine.table_query import Query
from hearth.engine.table_selection import Selection
from hearth.table_hints import row_hints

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
        )

    if not workbook:
        opened = _opener(path, archive.member.filename if archive else None)
        return _delimited(lambda codec: _scan_csv(opened, fresh(), codec), encoding)
    from hearth.engine.table_xlsx import sheets  # noqa: PLC0415 - XLSX worker only

    selection = fresh()
    for name, rows in sheets(path, parsed, selection.cannot_hold, selection.expired):
        selection.scan(name, iter(rows))
        if selection.partial or selection.timed_out:
            break
    return selection


def select_bound(path: Path, parsed: Query, limit: int, encoding: str, plan: Scan) -> Selection:
    """Rows with the question's bindings; again without those no row held, if none matched.

    "TOT_TRK_AADT QZ" names a numeric column followed by a county: no row's TOT_TRK_AADT
    is QZ, so the words are read as row values in a second scan.
    """
    selection = select(path, parsed, limit, encoding, plan)
    dead = frozenset(selection.seen - selection.held_bindings)
    if not dead or selection.matches or selection.keys.groups or selection.timed_out:
        return selection
    again = select(path, parsed, limit, encoding, plan, dropped=dead)
    rows = [*again.sample, *(item for group in again.keys.groups.values() for item in group.rows)]
    held = frozenset().union(*(item.found for item in rows))
    # Name a binding whose value no row holds even as a loose word: "RTE 999".
    again.unbound = sorted(label for label in dead if not set(label.casefold().split()[1:]) & held)
    return again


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
    return _with_note(note, row_hints(selection.result()))


if __name__ == "__main__":
    query, limit, encoding, budget, start, export, can_export, source, tool = json.load(sys.stdin)
    if export:
        from hearth.engine.table_export import export_rows

        sys.stdout.write(export_rows(Path(sys.argv[1]), query, encoding, budget, *export))
    elif query:
        with replying(source, tool):
            sys.stdout.write(
                scan(
                    Path(sys.argv[1]), query, limit, encoding, budget, start, can_export=can_export
                )
            )
    else:
        from hearth.engine.table_preview import preview

        sys.stdout.write(preview(Path(sys.argv[1]), limit, encoding))
