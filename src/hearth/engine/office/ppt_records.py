"""The records of a PowerPoint 97 stream and where each saved object now is (MS-PPT).

A file saved incrementally keeps older copies; the chain of user edits says which is current.
"""

from __future__ import annotations

import struct
from collections.abc import Iterator
from dataclasses import dataclass

from hearth.engine.office.limits import OfficeRefused

USER_EDIT, PERSIST_DIRECTORY = 0x0FF5, 0x1772
_MAX_DEPTH = 32
_MAX_EDITS = 1_000


@dataclass(frozen=True, slots=True)
class Record:
    kind: int
    instance: int
    start: int  # of its data
    end: int
    container: bool


def records(data: bytes, start: int, end: int) -> Iterator[Record]:
    """The records between `start` and `end`, side by side; one that overruns ends them."""
    at = start
    while at + 8 <= end:
        head, kind, size = struct.unpack_from("<HHI", data, at)
        if size > end - at - 8:
            return
        yield Record(kind, head >> 4, at + 8, at + 8 + size, head & 0xF == 0xF)
        at += 8 + size


def inside(data: bytes, container: Record) -> Iterator[Record]:
    """Every record of a container, in file order, containers before their content."""
    waiting = [records(data, container.start, container.end)]
    while waiting:
        found = next(waiting[-1], None)
        if found is None:
            waiting.pop()
            continue
        yield found
        if found.container and len(waiting) < _MAX_DEPTH:
            waiting.append(records(data, found.start, found.end))


def record_at(data: bytes, offset: int, kind: int) -> Record:
    found = next(records(data, offset, len(data)), None)
    if found is None or found.kind != kind:
        raise OfficeRefused("The PowerPoint file is damaged or cut off")
    return found


def persisted(data: bytes, edit_offset: int) -> tuple[dict[int, int], int]:
    """Where each saved object is, and the number of the document object."""
    offsets: dict[int, int] = {}
    document = 0
    seen: set[int] = set()
    directories: set[int] = set()
    while edit_offset and edit_offset not in seen and len(seen) < _MAX_EDITS:
        seen.add(edit_offset)
        edit = record_at(data, edit_offset, USER_EDIT)
        if edit.end - edit.start < 20:
            raise OfficeRefused("The PowerPoint file is damaged or cut off")
        previous, directory_at, number = struct.unpack_from("<III", data, edit.start + 8)
        document = document or number
        if directory_at in directories:  # one saved directory serves one edit
            break
        directories.add(directory_at)
        directory = record_at(data, directory_at, PERSIST_DIRECTORY)
        at = directory.start
        while at + 4 <= directory.end:
            entry = struct.unpack_from("<I", data, at)[0]
            first, count = entry & 0xFFFFF, entry >> 20
            at += 4
            count = min(count, (directory.end - at) // 4)
            for index, offset in enumerate(struct.unpack_from(f"<{count}I", data, at)):
                offsets.setdefault(first + index, offset)  # the newest edit is read first
            at += count * 4
        edit_offset = previous
    return offsets, document
