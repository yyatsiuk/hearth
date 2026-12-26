"""The streams of an OLE compound file (MS-CFB), the container of Word, PowerPoint and Excel 97.

The file is untrusted: every sector number is checked against the file, every chain is
bounded by the sectors the file has, and only the root storage's entries are listed.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

_SIGNATURE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_END = 0xFFFFFFFA  # sector numbers from here up are markers, not sectors
_NONE = 0xFFFFFFFF
_ENTRY = 128
_MINI_SECTOR = 64


class CompoundError(ValueError):
    """The file is not a sound compound file."""


@dataclass(frozen=True, slots=True)
class _Entry:
    name: str
    kind: int
    left: int
    right: int
    child: int
    start: int
    size: int


def _words(data: bytes) -> tuple[int, ...]:
    return struct.unpack(f"<{len(data) // 4}I", data[: len(data) // 4 * 4])


class Compound:
    def __init__(self, body: bytes) -> None:
        if len(body) < 512 or not body.startswith(_SIGNATURE):
            raise CompoundError("Not an OLE compound file")
        shift = struct.unpack_from("<H", body, 30)[0]
        if shift not in {9, 12}:
            raise CompoundError("Unknown sector size")
        self._body, self._size = body, 1 << shift
        count = max(0, len(body) // self._size)
        self._fat = self._read_fat(count)
        directory_start, _, self._cutoff, mini_start = struct.unpack_from("<4I", body, 48)
        self._entries = self._read_directory(self._chain(directory_start))
        if not self._entries:
            raise CompoundError("The directory is empty")
        root = self._entries[0]
        self._mini_fat = _words(self._chain(mini_start)) if mini_start < _END else ()
        self._mini = self._chain(root.start)[: root.size] if root.start < _END else b""
        self._streams = self._root_streams(root)
        self.names = frozenset(self._streams)

    def _sector(self, number: int) -> bytes:
        start = (number + 1) * self._size
        if number >= _END or start >= len(self._body):
            raise CompoundError("A sector lies outside the file")
        return self._body[start : start + self._size]

    def _read_fat(self, count: int) -> tuple[int, ...]:
        wanted = struct.unpack_from("<I", self._body, 44)[0]
        next_difat, difats = struct.unpack_from("<2I", self._body, 68)
        if wanted > count or difats > count:
            raise CompoundError("The allocation table is larger than the file")
        places = list(struct.unpack_from("<109I", self._body, 76))
        for _ in range(difats):
            if next_difat >= _END:
                break
            words = _words(self._sector(next_difat))
            places += words[:-1]
            next_difat = words[-1] if words else _NONE
        return _words(b"".join(self._sector(n) for n in places[:wanted]))

    def _chain(self, start: int) -> bytes:
        parts: list[bytes] = []
        limit = len(self._body) // self._size
        number = start
        while number < _END:
            if len(parts) >= limit:
                raise CompoundError("A sector chain loops")
            parts.append(self._sector(number))
            if number >= len(self._fat):
                raise CompoundError("A sector chain leaves the allocation table")
            number = self._fat[number]
        return b"".join(parts)

    def _read_directory(self, data: bytes) -> list[_Entry]:
        entries = []
        for at in range(0, len(data) - _ENTRY + 1, _ENTRY):
            length = min(struct.unpack_from("<H", data, at + 64)[0], 64)
            name = data[at : at + max(0, length - 2)].decode("utf-16-le", errors="replace")
            left, right, child = struct.unpack_from("<3I", data, at + 68)
            start = struct.unpack_from("<I", data, at + 116)[0]
            size = struct.unpack_from("<Q", data, at + 120)[0]
            if self._size == 512:  # version 3 files may leave the high half unset
                size &= 0xFFFFFFFF
            entries.append(_Entry(name, data[at + 66], left, right, child, start, size))
        return entries

    def _root_streams(self, root: _Entry) -> dict[str, _Entry]:
        found: dict[str, _Entry] = {}
        waiting, seen = [root.child], set[int]()
        while waiting:
            number = waiting.pop()
            if number >= len(self._entries) or number in seen:
                continue
            seen.add(number)
            entry = self._entries[number]
            waiting += [entry.left, entry.right]
            if entry.kind == 2:
                found[entry.name] = entry
        return found

    def stream(self, name: str) -> bytes:
        entry = self._streams.get(name)
        if entry is None:
            raise CompoundError(f"The {name} stream is missing")
        if entry.size > len(self._body):
            raise CompoundError(f"The {name} stream is longer than the file")
        data = (
            self._mini_chain(entry.start) if entry.size < self._cutoff else self._chain(entry.start)
        )
        if len(data) < entry.size:
            raise CompoundError(f"The {name} stream is cut off")
        return data[: entry.size]

    def _mini_chain(self, start: int) -> bytes:
        parts: list[bytes] = []
        limit = len(self._mini) // _MINI_SECTOR
        number = start
        while number < _END:
            if len(parts) >= limit or number >= len(self._mini_fat):
                raise CompoundError("A short sector chain is broken")
            parts.append(self._mini[number * _MINI_SECTOR : (number + 1) * _MINI_SECTOR])
            number = self._mini_fat[number]
        return b"".join(parts)
