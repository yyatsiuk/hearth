"""The paragraph properties of a Word 97 file: its style, and whether it is in a table."""

from __future__ import annotations

import struct
from bisect import bisect_right
from dataclasses import dataclass

_IN_TABLE, _ROW_END, _OUTLINE = 0x2416, 0x2417, 0x2640
_TABLE_DEFINITION = 0xD608
_PAGE = 512


@dataclass(frozen=True, slots=True)
class Paragraph:
    """The bytes `start` to `end` of the main stream are one paragraph."""

    start: int
    end: int
    level: int = 0  # 1-9 for a heading
    in_table: bool = False
    row_end: bool = False


def _operand_size(sprm: int, data: bytes, at: int) -> int:
    size = {0: 1, 1: 1, 2: 2, 3: 4, 4: 2, 5: 2, 7: 3}.get(sprm >> 13)
    if size is not None:
        return size
    if at >= len(data):
        return 1
    if sprm == _TABLE_DEFINITION:  # its length is two bytes and counts one of them
        return int.from_bytes(data[at : at + 2], "little") + 1
    return data[at] + 1


def _paragraph(start: int, end: int, data: bytes) -> Paragraph:
    if len(data) < 2:
        return Paragraph(start, end)
    style = struct.unpack_from("<H", data)[0]
    level = style if 1 <= style <= 9 else 0  # Word's fixed indices of Heading 1 to 9
    in_table = row_end = False
    at = 2
    while at + 2 <= len(data):
        sprm = struct.unpack_from("<H", data, at)[0]
        at += 2
        value = data[at] if at < len(data) else 0
        if sprm == _IN_TABLE:
            in_table = bool(value)
        elif sprm == _ROW_END:
            row_end = bool(value)
        elif sprm == _OUTLINE and value < 9:
            level = value + 1
        at += _operand_size(sprm, data, at)
    return Paragraph(start, end, level, in_table, row_end)


def _page(data: bytes) -> list[Paragraph]:
    """One 512-byte page of paragraph properties (PapxFkp)."""
    count = data[-1]
    if (count + 1) * 4 + count * 13 > _PAGE - 1:
        return []
    bounds = struct.unpack_from(f"<{count + 1}I", data)
    found = []
    for index in range(count):
        at = data[(count + 1) * 4 + index * 13] * 2
        props = b""
        if at:
            size = data[at] * 2 - 1
            if size < 0:  # a zero byte: the next one is the size in words
                at, size = at + 1, data[at + 1] * 2 if at + 1 < _PAGE else 0
            props = data[at + 1 : at + 1 + size]
        found.append(_paragraph(bounds[index], bounds[index + 1], props))
    return found


class Paragraphs:
    def __init__(self, main: bytes, bin_table: bytes) -> None:
        """`bin_table` (PlcBtePapx) says which pages of `main` hold the properties."""
        count = max(0, (len(bin_table) - 4) // 8)
        numbers = struct.unpack_from(f"<{count}I", bin_table, (count + 1) * 4) if count else ()
        found: list[Paragraph] = []
        for number in dict.fromkeys(n & 0x3FFFFF for n in numbers):
            data = main[number * _PAGE : (number + 1) * _PAGE]
            if len(data) == _PAGE:
                found += _page(data)
        self._found = sorted(found, key=lambda p: p.start)
        self._starts = [p.start for p in self._found]

    def at(self, place: int) -> Paragraph:
        index = bisect_right(self._starts, place) - 1
        if index >= 0 and place < self._found[index].end:
            return self._found[index]
        return Paragraph(place, place)
