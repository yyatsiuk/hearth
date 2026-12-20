"""The columns and first rows of a data file too large to read whole."""

import csv
import io
from collections.abc import Iterator, Sequence
from itertools import islice
from pathlib import Path

from hearth.engine.direct import client as direct
from hearth.engine.office.formulas import marks_in, shown_note
from hearth.engine.table.archive import file_note, layout, size_text
from hearth.engine.table.delimited import PLAIN, Declared
from hearth.engine.table.header import filled, positional, split_header
from hearth.engine.table.query import Query
from hearth.engine.table.rows import MAX_COLUMNS
from hearth.engine.table.scan import _delimited, _dialect, _opener, _with_note
from hearth.text.markdown_table import table

FIRST_ROWS = 3
# Every column name is listed, so a query can name the measure exactly.
_NAMES_CHARS = 1200


def _names(header: Sequence[object]) -> str:
    names = [" ".join(str(value).split()) for value in header if filled([value])]
    text = ""
    for count, name in enumerate(names):
        more = f" ({len(names) - count} more)"
        if len(text) + len(name) + 2 + len(more) > _NAMES_CHARS:
            return text + more
        text += (", " if text else "") + name
    return text


def _section(name: str, rows: Iterator[Sequence[object]]) -> str:
    header, rest = split_header(rows)
    width = max((i + 1 for i, value in enumerate(header) if filled([value])), default=0)
    if not width:
        return f"{name}: empty." if name else "Empty."
    first = list(islice((row for row in rest if filled(row)), FIRST_ROWS))
    shown = min(width, MAX_COLUMNS)
    lines = [f"{name + ': ' if name else ''}{width} columns: {_names(header)}"]
    if width > shown:
        lines.append(f"First rows, the first {shown} columns:")
    grid = [list(header[:shown]), *(list(row[:shown]) for row in first)]
    lines.append(table(grid))
    if note := shown_note(marks_in(grid)):
        lines.append(note)
    return "\n".join(lines)


def _sections(path: Path, encoding: str, member: str | None, declared: Declared) -> Iterator[str]:
    def read(codec: str) -> str:
        opened = _opener(path, member)
        dialect = _dialect(opened, codec, declared)
        with opened() as raw, io.TextIOWrapper(raw, encoding=codec, newline="") as source:
            records = csv.reader(source, dialect, strict=True)
            return _section("", records if declared.header else positional(records))

    yield _delimited(read, encoding)


def _sheets(path: Path) -> Iterator[str]:
    from hearth.engine.table.xlsx import sheets  # noqa: PLC0415 - workbooks only

    for name, rows in sheets(path, Query.parse(""), lambda labels: False, lambda: False):
        yield _section(f"Sheet {name}", iter(rows))


def preview(path: Path, limit: int, encoding: str = "utf-8-sig", declared: Declared = PLAIN) -> str:
    """Each sheet's header (found under any title block) and first rows, within `limit`."""
    workbook, archive = layout(path)
    # The reply's own lead states a large file's size; an archive's members are said here.
    note = file_note(path, archive, limit // 3) if archive else ""
    room = limit - len(note) - 1 if note else limit
    member = archive.member.filename if archive else None
    sections = (
        _sheets(path)
        if workbook
        else _sections(path, encoding, member, declared.named(member) if member else declared)
    )
    kept: list[str] = []
    for section in sections:
        if sum(len(text) + 1 for text in kept) + len(section) > room:
            break
        kept.append(section)
    return _with_note(note, "\n".join(kept))


def preview_lead(path: Path, transfer_limit: int) -> str:
    """Why a whole read shows columns and first rows, and how to read the rows."""
    size = path.stat().st_size
    if size > direct.TEXT_CAP:
        why = (
            f"This data file is {size_text(size)} ({size:,} bytes), over the "
            f"{size_text(direct.TEXT_CAP)} limit for reading a file whole, so offset cannot "
            "page it."
        )
    else:
        why = "This is a zipped data file, which is not read whole."
    return (
        f"{why} A query reads all of its rows (up to {size_text(transfer_limit)}): pass row "
        "values and an exact column name. Its columns and first rows:"
    )
