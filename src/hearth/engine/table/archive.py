"""A zipped data file: the delimited file inside it, the side files beside it, its size."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import IO
from zipfile import BadZipFile, ZipFile, ZipInfo, is_zipfile

from hearth.engine.direct import client as direct
from hearth.engine.office.kinds import OLE, package_kind, zip_package
from hearth.engine.table.store import TableKind

_DATA = (".csv", ".tsv", ".txt")
GZIP_MAGIC = b"\x1f\x8b"
MAX_MEMBERS = 4096
# Side files listed by name before the rest are counted.
_LISTED = 8


def size_text(size: int) -> str:
    if size < 1024**2:
        return f"{size / 1024:.1f} KiB"
    return f"{size / 1024**2:.1f} MiB"


@dataclass(frozen=True, slots=True)
class Archive:
    member: ZipInfo
    others: tuple[str, ...]


def is_book(path: Path) -> bool:
    """An XLS or ODS file, whose sheets office/sheets.py reads."""
    with path.open("rb") as stream:
        head = stream.read(8)
    if head == OLE:
        return package_kind(path.read_bytes()) == "xls"
    return head.startswith(b"PK\x03\x04") and zip_package(path) == "ods"


def layout(path: Path) -> tuple[bool, Archive | None]:
    """Whether the file is a workbook, and the data member when it is a zipped data file."""
    if is_book(path):
        return True, None
    if not is_zipfile(path):
        return False, None
    with ZipFile(path) as archive:
        infos = archive.infolist()
    if any(info.filename == "xl/workbook.xml" for info in infos):
        return True, None
    if len(infos) > MAX_MEMBERS:
        raise ValueError("Archive has too many members")
    files = [i for i in infos if not i.is_dir() and not i.filename.startswith("__MACOSX/")]
    data = [i for i in files if i.filename.lower().endswith(_DATA)]
    if not data:
        raise ValueError("The archive holds no CSV, TSV or text file")
    # FAOSTAT's bulk files hold the data beside small flag, code and note lists, and a
    # second copy without flags; the largest delimited member is the data.
    member = max(data, key=lambda info: info.file_size)
    return False, Archive(member, tuple(i.filename for i in files if i is not member))


@contextmanager
def member_stream(path: Path, name: str) -> Iterator[IO[bytes]]:
    with ZipFile(path) as archive, archive.open(name) as stream:
        yield stream


def gzipped(path: Path) -> bool:
    with path.open("rb") as stream:
        return stream.read(2) == GZIP_MAGIC


def file_note(path: Path, archive: Archive | None, room: int) -> str:
    """The file's size, and for an archive which member was read and what else it holds.

    Said for an archive, a gzipped file and a file over the inline cap, which a query read
    in full.
    """
    size = path.stat().st_size
    if archive is None and gzipped(path):
        # No unpacked size: the gzip trailer counts only its last member, and the UN's
        # file has several (it said 230.7 KiB of a far larger CSV).
        return f"File: {size_text(size)} GZIP ({size:,} bytes)."
    if archive is None:
        return f"File: {size_text(size)} ({size:,} bytes)." if size > direct.TEXT_CAP else ""
    member = archive.member
    line = (
        f"File: {size_text(size)} ZIP ({size:,} bytes); rows from {member.filename} "
        f"({size_text(member.file_size)} unzipped)."
    )
    others = archive.others
    tails = [
        " Also in the archive: "
        + ", ".join(others[:count])
        + (f" and {len(others) - count} more" if len(others) > count else "")
        + "."
        for count in range(min(len(others), _LISTED), 0, -1)
    ]
    tails += [f" {len(others)} other files in it."] if others else []
    tails.append("")
    return next((line + tail for tail in tails if len(line) + len(tail) <= room), "")


DATA_MEMBERS = (".csv", ".tsv", ".txt")
# The first entry of a workbook's ZIP is one of its own parts.
WORKBOOK_PARTS = ("[content_types].xml", "xl/", "_rels/", "docprops/", "customxml/")


def first_member(prefix: bytes) -> str:
    """The name of a ZIP's first entry, from its local header (30 fixed bytes, then the name)."""
    size = int.from_bytes(prefix[26:28], "little")
    return prefix[30 : 30 + size].decode("utf-8", "replace").lower()


def data_zip(prefix: bytes) -> bool:
    """A workbook or a zipped data file, not a software archive that would fill the cap."""
    if len(prefix) < 30 + int.from_bytes(prefix[26:28], "little"):
        return True  # a header cut by the first network chunk is judged by its contents later
    name = first_member(prefix)
    return name.endswith(DATA_MEMBERS) or name.startswith(WORKBOOK_PARTS)


def zip_kind(path: Path) -> TableKind | None:
    try:
        with ZipFile(path) as archive:
            names = archive.namelist()
    except (BadZipFile, OSError):
        return None
    if "xl/workbook.xml" in names:
        return "office"
    # A ZIP at a table URL can be another Office format even when its MIME is correct.
    if "word/document.xml" in names or "ppt/presentation.xml" in names:
        return "other_office"
    return "zip" if any(name.lower().endswith(DATA_MEMBERS) for name in names) else None
