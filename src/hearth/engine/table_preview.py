"""The columns and first rows of a data file too large to read whole."""

import csv
import io
from collections.abc import Iterator, Sequence
from itertools import islice
from pathlib import Path

from hearth.caller import arg, words
from hearth.engine import direct
from hearth.engine.office import table
from hearth.engine.table_archive import file_note, layout, size_text
from hearth.engine.table_header import filled, split_header
from hearth.engine.table_query import Query
from hearth.engine.table_rows import MAX_COLUMNS
from hearth.engine.table_scan import _delimited, _dialect, _opener, _with_note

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
    lines.append(table([list(header[:shown]), *(list(row[:shown]) for row in first)]))
    return "\n".join(lines)


def _sections(path: Path, encoding: str, member: str | None) -> Iterator[str]:
    def read(codec: str) -> str:
        opened = _opener(path, member)
        dialect = _dialect(opened, codec)
        with opened() as raw, io.TextIOWrapper(raw, encoding=codec, newline="") as source:
            return _section("", csv.reader(source, dialect, strict=True))

    yield _delimited(read, encoding)


def _sheets(path: Path) -> Iterator[str]:
    from hearth.engine.table_xlsx import sheets  # noqa: PLC0415 - workbooks only

    for name, rows in sheets(path, Query.parse(""), lambda labels: False, lambda: False):
        yield _section(f"Sheet {name}", iter(rows))


def preview(path: Path, limit: int, encoding: str = "utf-8-sig") -> str:
    """Each sheet's header (found under any title block) and first rows, within `limit`."""
    workbook, archive = layout(path)
    # The reply's own lead states a large file's size; an archive's members are said here.
    note = file_note(path, archive, limit // 3) if archive else ""
    room = limit - len(note) - 1 if note else limit
    sections = (
        _sheets(path)
        if workbook
        else _sections(path, encoding, archive.member.filename if archive else None)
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
            f"{size_text(direct.TEXT_CAP)} limit for reading a file whole, "
            f"so {arg('offset')} cannot "
            "page it."
        )
    else:
        why = "This is a zipped data file, which is not read whole."
    return (
        f"{why} {words('A query', '--query')} reads all of its rows "
        f"(up to {size_text(transfer_limit)}): pass row "
        "values and an exact column name. Its columns and first rows:"
    )
