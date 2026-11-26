"""Bounded, in-memory ZIP input and streamed rows from the official investigation layout."""

import hashlib
import io
import os
import re
import stat
import struct
import zlib
from collections.abc import Callable, Iterator
from datetime import date
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile, ZipInfo

MAX_COMPRESSED = 8 * 1024 * 1024
MAX_EXPANDED = 512 * 1024 * 1024
MAX_RECORDS = 250_000
MAX_LINE = 64 * 1024
_CHUNK = 64 * 1024
_MEMBER = "FLAT_INV.txt"
_DATE = re.compile(rb"[0-9]{8}")
_ACTION = re.compile(rb"[A-Z][A-Z0-9-]{2,19}")
type Record = tuple[str, str, int, str, str | None, str | None, str]


def read_original(saved_path: str, root: Path) -> tuple[str, bytes]:
    """Open a regular, owned original without following any links below the output root."""
    path = Path(saved_path)
    relative = path.relative_to(root, walk_up=False) if path.is_relative_to(root) else None
    if not relative or not relative.parts or ".." in relative.parts:
        raise ValueError("saved original is outside the expected output location")
    with os.fdopen(_open_file(root, relative.parts), "rb") as file:
        info = os.fstat(file.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
            or not 0 < info.st_size <= MAX_COMPRESSED
        ):
            raise ValueError("saved original has invalid ownership, type or size")
        data = file.read(MAX_COMPRESSED + 1)
    digest = hashlib.sha256(data).hexdigest()
    digest_named = re.fullmatch(r"[0-9a-f]{24}\.bin", path.name)
    if (
        (digest_named and digest[:24] != path.stem)
        or not data.startswith(b"PK\x03\x04")
        or len(data) != info.st_size
    ):
        raise ValueError("saved original has the wrong digest, size or ZIP signature")
    return digest, data


def _open_file(root: Path, parts: tuple[str, ...]) -> int:
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    directory = os.open(root, flags)
    try:
        for part in parts[:-1]:
            next_directory = os.open(part, flags, dir_fd=directory)
            os.close(directory)
            directory = next_directory
        return os.open(parts[-1], os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=directory)
    finally:
        os.close(directory)


def _compressed_member(data: bytes) -> tuple[ZipInfo, memoryview]:
    # Inspect the end record before zipfile allocates objects for every central directory entry.
    end = data.rfind(b"PK\x05\x06", max(0, len(data) - 65557))
    if end < 0 or end + 22 > len(data):
        raise BadZipFile("missing ZIP end record")
    disk, start_disk, local, total, size, start, comment = struct.unpack_from(
        "<4H2IH", data, end + 4
    )
    if (
        (disk, start_disk, local, total) != (0, 0, 1, 1)
        or start + size != end
        or end + 22 + comment != len(data)
    ):
        raise BadZipFile("expected a single ZIP entry")
    if not 46 <= size <= 196653 or data[start : start + 4] != b"PK\x01\x02":
        raise BadZipFile("invalid central directory")
    name, extra, note = struct.unpack_from("<3H", data, start + 28)
    if 46 + name + extra + note != size:
        raise BadZipFile("unexpected central directory entries")
    with ZipFile(io.BytesIO(data)) as archive:
        info = archive.infolist()[0]
        mode = stat.S_IFMT(info.external_attr >> 16)
        if (
            info.orig_filename != _MEMBER
            or info.header_offset != 0
            or mode not in (0, stat.S_IFREG)
            or info.external_attr & 0x10
            or info.flag_bits & ~0x80E
            or info.compress_type not in (ZIP_DEFLATED, ZIP_STORED)
            or not 0 < info.file_size <= MAX_EXPANDED
        ):
            raise BadZipFile("invalid ZIP member, type or size")
        # Opening checks the local filename and overlap against the central entry.
        with archive.open(info):
            pass
    flags, method = struct.unpack_from("<2H", data, 6)
    name_length, extra_length = struct.unpack_from("<2H", data, 26)
    offset = 30 + name_length + extra_length
    stop = offset + info.compress_size
    if flags != info.flag_bits or method != info.compress_type or stop > start:
        raise BadZipFile("inconsistent ZIP headers")
    if not flags & 8 and (
        stop != start
        or struct.unpack_from("<3I", data, 14) != (info.CRC, info.compress_size, info.file_size)
    ):
        raise BadZipFile("inconsistent ZIP member size or CRC")
    if flags & 8 and data[stop:start] not in (
        struct.pack("<3I", info.CRC, info.compress_size, info.file_size),
        struct.pack("<4I", 0x08074B50, info.CRC, info.compress_size, info.file_size),
    ):
        raise BadZipFile("invalid ZIP data descriptor")
    return info, memoryview(data)[offset:stop]


def _chunks(data: bytes, check: Callable[[], None]) -> Iterator[bytes]:
    info, source = _compressed_member(data)
    inflater = zlib.decompressobj(-15) if info.compress_type == ZIP_DEFLATED else None
    count = crc = 0
    for index in range(0, len(source), _CHUNK):
        pending = bytes(source[index : index + _CHUNK])
        while pending:
            check()
            block = inflater.decompress(pending, _CHUNK) if inflater else pending
            pending = inflater.unconsumed_tail if inflater else b""
            count += len(block)
            if count > min(MAX_EXPANDED, info.file_size):
                raise BadZipFile("expanded size exceeds limit or disagrees with ZIP entry")
            crc = zlib.crc32(block, crc)
            yield block
    if (
        count != info.file_size
        or crc != info.CRC
        or (inflater and (not inflater.eof or inflater.unused_data))
    ):
        raise BadZipFile("incomplete stream, size or CRC mismatch")


def _iso_date(raw: bytes) -> str:
    if not _DATE.fullmatch(raw):
        raise ValueError("invalid investigation date")
    try:
        return date.fromisoformat(raw.decode("ascii")).isoformat()
    except ValueError:
        raise ValueError("invalid investigation date") from None


def _label(raw: bytes, maximum: int) -> str:
    text = raw.strip().decode("cp1252")
    if len(text) > maximum or not text.isprintable():
        raise ValueError("invalid investigation label")
    return text


def _record(line: bytes) -> Record | None:
    # Publisher layout fields 1-11. Never decode or retain field 11 (the long summary).
    parts = line.rstrip(b"\r").split(b"\t", 10)
    if len(parts) != 11 or not _ACTION.fullmatch(parts[0].strip()):
        raise ValueError("invalid investigation row layout or action number")
    make, model = (_label(raw, 160).upper() for raw in parts[1:3])
    year = parts[3].strip()
    if not year or year in {b"0000", b"9999"} or not make or not model:
        return None  # Equipment/unknown-year rows cannot identify an exact model year.
    if not re.fullmatch(rb"[0-9]{4}", year):
        raise ValueError("invalid model year")
    action = parts[0].strip().decode("ascii")
    try:
        opened = _iso_date(parts[6].strip())
        closed = _iso_date(parts[7].strip()) if parts[7].strip() else None
        subject = _label(parts[9], 512)
    except ValueError:
        # Mark this model's rows unusable without poisoning unrelated model-year projections.
        return make, model, int(year), action, None, None, ""
    return make, model, int(year), action, opened, closed, subject


def records(data: bytes, check: Callable[[], None]) -> Iterator[Record]:
    pending = b""
    count = 0
    for chunk in _chunks(data, check):
        lines = (pending + chunk).split(b"\n")
        pending = lines.pop()
        if len(pending) > MAX_LINE:
            raise ValueError("investigation line exceeds byte limit")
        for line in lines:
            count += 1
            if count > MAX_RECORDS or len(line) > MAX_LINE:
                raise ValueError("investigation record or line limit exceeded")
            if item := _record(line):
                yield item
    if pending:
        count += 1
        if count > MAX_RECORDS:
            raise ValueError("investigation record limit exceeded")
        if item := _record(pending):
            yield item
    if not count:
        raise ValueError("empty investigation table")
