"""How much of an Office file is opened and shown: caps on its archive and its tables."""

from __future__ import annotations

import io
import zipfile
from collections.abc import Iterable, Sequence
from typing import Literal

from hearth.engine.office.kinds import PackageKind

OfficeKind = Literal["docx", "pptx", "xlsx"] | PackageKind

# A spreadsheet can hold a million rows; agents need its shape and its first screens.
MAX_ROWS = 200
MAX_COLUMNS = 30


# A small file can inflate enormously (an 18 KB .docx cost 17 s and 479 MB in a worker thread
# that the read deadline cannot stop), so every archive is measured before a parser sees it.
# The attacks measured so far ran at 300:1 or more; real OOXML is usually under 15:1, so a
# member that is large and compresses past MAX_RATIO is refused whatever its size. Absolute caps
# bound what is left: a stored part has ratio 1 and would still reach the parser. Worksheets
# stream and stop after MAX_ROWS, so they are exempt from the ratio and held only by MAX_SHEET.
MAX_MEMBERS = 4096
RATIO_FLOOR = 1024**2  # a member this small cannot cost much, whatever its ratio
MAX_RATIO = 100
MAX_PART_BYTES = 64 * 1024**2
MAX_TOTAL_BYTES = 256 * 1024**2
MAX_SHEET_BYTES = 768 * 1024**2


class OfficeRefused(ValueError):
    """A file that is not read, for a reason the reply can say."""


class OfficeTooLarge(OfficeRefused):
    """The archive would inflate past a cap; the message says which and by how much."""


class OfficeEncrypted(OfficeRefused):
    """The file needs a password."""


def check_expansion(body: bytes, kind: OfficeKind) -> None:
    """Refuse a package by its declared sizes before any parser inflates it.

    A zip reader never returns more bytes than a member's declared size, so these headers bound
    what the parsers can be handed. Raises `zipfile.BadZipFile` for a damaged archive.
    """
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        members = archive.infolist()
    mb = 1024**2
    if len(members) > MAX_MEMBERS:
        raise OfficeTooLarge(f"{kind} has {len(members):,} members (the cap is {MAX_MEMBERS:,})")
    sheets = [m for m in members if kind == "xlsx" and m.filename.startswith("xl/worksheets/")]
    # An OpenDocument spreadsheet's rows are one part, streamed like worksheets (office/sheets.py):
    # repetitive rows compress past the ratio, so only its absolute size holds it.
    if kind == "ods":
        sheets = [m for m in members if m.filename == "content.xml"]
        if any(m.file_size > MAX_PART_BYTES for m in sheets):
            raise OfficeTooLarge(f"ods content expands past {MAX_PART_BYTES // mb} MB")
    parts = [m for m in members if m not in sheets]
    for member in parts:
        size = member.file_size
        if size > RATIO_FLOOR and size > MAX_RATIO * max(member.compress_size, 1):
            raise OfficeTooLarge(
                f"{kind} member {member.filename} expands {size // max(member.compress_size, 1)}"
                f" times to {size // mb} MB (the cap is {MAX_RATIO} times)"
            )
        if size > MAX_PART_BYTES:
            raise OfficeTooLarge(
                f"{kind} member {member.filename} expands to {size // mb} MB "
                f"(the cap is {MAX_PART_BYTES // mb} MB per member)"
            )
    total = sum(m.file_size for m in parts)
    if total > MAX_TOTAL_BYTES:
        raise OfficeTooLarge(
            f"{kind} expands to {total // mb} MB (the cap is {MAX_TOTAL_BYTES // mb} MB)"
        )
    if sum(m.file_size for m in sheets) > MAX_SHEET_BYTES:
        raise OfficeTooLarge(f"{kind} sheets expand past {MAX_SHEET_BYTES // mb} MB")


def trimmed(rows: Iterable[Sequence[object]]) -> tuple[list[list[object]], bool, int]:
    """Rows cut to the limits, whether rows were left out, and the widest row seen."""
    kept: list[list[object]] = []
    more = False
    widest = 0
    for index, row in enumerate(rows):
        if index >= MAX_ROWS:
            more = True
            break
        widest = max(widest, len(row))
        kept.append(list(row[:MAX_COLUMNS]))
    while kept and all(value in (None, "") for value in kept[-1]):
        kept.pop()
    width = max(
        (max((i + 1 for i, v in enumerate(row) if v not in (None, "")), default=0) for row in kept),
        default=0,
    )
    return [row[:width] for row in kept], more, widest


def not_shown(count: int, noun: str) -> str:
    return f"1 {noun} is not shown." if count == 1 else f"{count} {noun}s are not shown."
