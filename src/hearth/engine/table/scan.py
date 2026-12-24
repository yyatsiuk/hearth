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
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import IO, cast

from hearth.engine.office.formulas import UNSAVED, shown_note
from hearth.engine.table.archive import file_note, gzipped, layout, member_stream
from hearth.engine.table.delimited import PLAIN, Declared, holds
from hearth.engine.table.header import positional
from hearth.engine.table.query import Query
from hearth.engine.table.selection import Selection

__all__ = ["Opener", "Scan", "Selection", "scan", "select", "select_bound"]

type Opener = Callable[[], AbstractContextManager[IO[bytes]]]


_SAMPLE = 8192


def _dialect(
    opened: Opener, encoding: str, declared: Declared = PLAIN
) -> type[csv.Dialect] | csv.Dialect:
    with opened() as raw, io.TextIOWrapper(raw, encoding=encoding, newline="") as source:
        sample = source.read(_SAMPLE)
    if "\x00" in sample or sample.lstrip().startswith("<"):
        raise ValueError("Expected delimited text")
    # A TSV the server declared is read by its tabs when the sample splits at them into one
    # width. The sniffer counts commas inside the fields (a surname-first "Doe, Jane") and
    # takes the comma for the separator. An undeclared or inconsistent file is still sniffed.
    if declared.delimiter and holds(
        sample, declared.delimiter, cut=len(sample) >= _SAMPLE, header=declared.header
    ):
        return csv.excel_tab
    try:
        return csv.Sniffer().sniff(sample, delimiters=",\t;|")
    except csv.Error:
        return csv.excel


def _scan_csv(
    opened: Opener, selection: Selection, encoding: str, declared: Declared = PLAIN
) -> Selection:
    dialect = _dialect(opened, encoding, declared)
    with opened() as raw, io.TextIOWrapper(raw, encoding=encoding, newline="") as source:
        records = csv.reader(source, dialect, strict=True)
        # A file that declares no header line has data in its first record.
        selection.scan("", records if declared.header else positional(records), text_rows=True)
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
    declared: Declared = PLAIN
    every_sheet: bool = False  # also search the sheets a question does not name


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
        declared = plan.declared.named(archive.member.filename) if archive else plan.declared
        return _delimited(lambda codec: _scan_csv(opened, fresh(), codec, declared), encoding)
    from hearth.engine.table.xlsx import sheets  # noqa: PLC0415 - XLSX worker only

    selection = fresh()
    for name, rows in sheets(
        path,
        parsed,
        selection.cannot_hold,
        selection.expired,
        selection.bound_columns,
        selection.excludes,
        tuple if plan.every_sheet else selection.choose_sheets,
    ):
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
    """The matching rows of the sheets the question names, or of every sheet when it names none
    or they hold no match."""
    found = _select_bound(path, parsed, limit, encoding, plan)
    if found.sheets and not _found(found):
        return _select_bound(path, parsed, limit, encoding, replace(plan, every_sheet=True))
    return found


def _select_bound(path: Path, parsed: Query, limit: int, encoding: str, plan: Scan) -> Selection:
    """Rows with the question's bindings; again without those no row held, if none matched.

    "TOT_TRK_AADT QZ" names a numeric column followed by a county: no row's TOT_TRK_AADT
    is QZ, so the words are read as row values in a second scan. A bare number before a
    column name ("50 Rank") binds only in a last scan, when neither reading found a row, so
    a question that already finds its rows (a year before a measure) keeps its answer.

    A comparison the question states ("Rank is 50", "RTE 999") is never read as words: no row
    holds it, so none answers, and the reply says so (`Selection.notes`). Reading "Rank is 50
    State MA" without its rank returned Boston, rank 2, as a match.
    """
    first = select(path, parsed, limit, encoding, plan)
    if _found(first) or first.strict - first.held_bindings:
        return first
    dead = frozenset(first.seen - first.strict - first.held_bindings)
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


def scan(  # noqa: PLR0913 - the worker's request, one field each
    path: Path,
    query: str,
    limit: int,
    encoding: str = "utf-8-sig",
    budget_s: float | None = None,
    start: int = 0,
    *,
    can_export: bool = True,
    declared: Declared = PLAIN,
) -> str:
    parsed = Query.parse(query)
    stop_at = math.inf if budget_s is None else time.monotonic() + budget_s
    _, archive = layout(path)
    note = file_note(path, archive, limit // 3)
    room = limit - len(note) - 1 if note else limit

    def read(size: int) -> tuple[str, bool]:
        selection = select_bound(
            path, parsed, size, encoding, Scan(start, stop_at=stop_at, declared=declared)
        )
        selection.can_export = can_export
        return selection.result(), selection.timed_out

    body, timed_out = read(room)
    if marks := body.count(UNSAVED):
        # Formula cells with no stored result are marked in the rows; the reply says what the
        # mark is, inside the room the reply has (read again with less when it would not fit).
        extra = shown_note(marks)
        if len(body) + 1 + len(extra) > room and not timed_out:
            body, _ = read(room - len(extra) - 1)
            extra = shown_note(body.count(UNSAVED))
        body = f"{body}\n{extra}" if extra else body
    return _with_note(note, body)


if __name__ == "__main__":
    # Bytes, not text: through a pipe Windows would use the ANSI code page both ways.
    query, limit, encoding, budget, start, export, can_export, *rest = json.loads(
        sys.stdin.buffer.read()
    )
    # The layout the server declared comes last; a daemon that predates it sends none.
    declared = Declared(*rest[0]) if rest else PLAIN
    if export:
        from hearth.engine.table.export import export_rows

        target, fmt = export
        reply = export_rows(Path(sys.argv[1]), query, encoding, budget, target, fmt, declared)
    elif query:
        reply = scan(
            Path(sys.argv[1]),
            query,
            limit,
            encoding,
            budget,
            start,
            can_export=can_export,
            declared=declared,
        )
    else:
        from hearth.engine.table.preview import preview

        reply = preview(Path(sys.argv[1]), limit, encoding, declared)
    sys.stdout.buffer.write(reply.encode())
