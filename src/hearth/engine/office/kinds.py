"""What an old office file, an RTF file or an OpenDocument or EPUB package is, by its bytes."""

from __future__ import annotations

import io
import re
import zipfile
import zlib
from pathlib import Path
from typing import BinaryIO, Literal

from hearth.engine.office.cfb import Compound, CompoundError

PackageKind = Literal["xls", "doc", "ppt", "rtf", "encrypted", "epub", "odt", "ods", "odp"]

# The signature of an OLE compound file: old Excel, Word and PowerPoint, and encrypted OOXML.
OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
# An Excel file's compound directory names its stream "Workbook" (BIFF8) or "Book" (BIFF5),
# NUL-padded; a Word file that only mentions the word in its text has no such padding.
_XLS_STREAMS = tuple(name.encode("utf-16-le") + bytes(8) for name in ("Workbook", "Book"))
_OLE_STREAMS: tuple[tuple[str, PackageKind], ...] = (
    ("WordDocument", "doc"),
    ("PowerPoint Document", "ppt"),
    ("Workbook", "xls"),
    ("Book", "xls"),
    ("EncryptedPackage", "encrypted"),
)
_ROOT_ENTRY = re.compile(rb"""<[^<>]*full-path=["']/["'][^<>]*>""")
_MEDIA_TYPE = re.compile(rb"""media-type=["']([^"']*)["']""")
# The root entry is the manifest's first.
_MANIFEST_HEAD = 4096
_PACKAGES: dict[bytes, PackageKind] = {
    b"application/epub+zip": "epub",
    b"application/vnd.oasis.opendocument.text": "odt",
    b"application/vnd.oasis.opendocument.spreadsheet": "ods",
    b"application/vnd.oasis.opendocument.presentation": "odp",
}


def _declared(archive: zipfile.ZipFile) -> bytes:
    """The media type the package states: its `mimetype` member, or its ODF manifest's root."""
    if "mimetype" in archive.namelist():
        with archive.open("mimetype") as member:
            return member.read(100).strip()
    # Some tools repack an OpenDocument file without the `mimetype` member.
    with archive.open("META-INF/manifest.xml") as member:
        entry = _ROOT_ENTRY.search(member.read(_MANIFEST_HEAD))
    found = _MEDIA_TYPE.search(entry[0]) if entry else None
    return found[1] if found else b""


def zip_package(source: Path | BinaryIO) -> PackageKind | None:
    try:
        with zipfile.ZipFile(source) as archive:
            return _PACKAGES.get(_declared(archive))
    except (KeyError, zipfile.BadZipFile, OSError, RuntimeError, NotImplementedError, zlib.error):
        return None


def _ole_kind(body: bytes) -> PackageKind | None:
    """By the streams at the file's root: a Word file may hold a whole workbook inside."""
    try:
        names = Compound(body).names
    except CompoundError:
        names = frozenset()
    for stream, kind in _OLE_STREAMS:
        if stream in names:
            return kind
    return "xls" if any(name in body for name in _XLS_STREAMS) else None


def package_kind(body: bytes) -> PackageKind | None:
    """The kind of an OLE or RTF file, or of a ZIP that declares itself an EPUB or OpenDocument."""
    if body.startswith(OLE):
        return _ole_kind(body)
    if body.startswith(b"{\\rtf"):
        return "rtf"
    return zip_package(io.BytesIO(body)) if body.startswith(b"PK\x03\x04") else None
