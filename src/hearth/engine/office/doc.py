"""A Word 97-2003 file as Markdown (MS-DOC): the text through its piece table.

The piece table lists where each run of characters is, in order, so a file saved
incrementally reads right. Field instructions are left out and their results kept.
"""

from __future__ import annotations

import struct
from bisect import bisect_right
from collections.abc import Iterator
from dataclasses import dataclass

from hearth.engine.office.blocks import Blocks
from hearth.engine.office.cfb import Compound
from hearth.engine.office.doc_paragraphs import Paragraphs
from hearth.engine.office.limits import OfficeEncrypted, OfficeRefused

_WORD, _WORD_6 = 0xA5EC, 0xA5DC
_WORD_97 = 0x00C1
_ENCRYPTED, _SECOND_TABLE = 0x0100, 0x0200
# Indices into the file information block's lists (FibRgLw97 and FibRgFcLcb97).
_CCP_TEXT, _CCP_FOOTNOTES, _CCP_HEADERS = 3, 4, 5
_PARAGRAPH_PAGES, _PIECES = 13, 33
# The text after the main document that is shown: footnotes, endnotes and text boxes.
_EXTRA = ((4, "Footnotes"), (8, "Endnotes"), (9, "Text boxes"))
# Characters that only mark something: pictures, drawn objects, note and comment references.
_MARKS = dict.fromkeys(map(ord, "\x01\x02\x03\x04\x05\x08\x1f"))
_SHOWN = _MARKS | {0x0B: "\n", 0x0C: "\n", 0x0E: "\n", 0x1E: "-", 0xA0: " "}


@dataclass(frozen=True, slots=True)
class _Piece:
    first: int  # character positions first to last are stored from byte `at`
    last: int
    at: int
    width: int


def _pairs(main: bytes) -> tuple[tuple[int, ...], tuple[tuple[int, int], ...]]:
    """The character counts and the (offset, length) list of the file information block."""
    at = 34 + struct.unpack_from("<H", main, 32)[0] * 2
    longs = struct.unpack_from("<H", main, at)[0]
    counts = struct.unpack_from(f"<{longs}I", main, at + 2)
    at += 2 + longs * 4
    pairs = struct.unpack_from("<H", main, at)[0]
    values = struct.unpack_from(f"<{pairs * 2}I", main, at + 2)
    if longs <= 9 or pairs <= _PIECES:
        raise OfficeRefused("The Word file information block is too short")
    return counts, tuple(zip(values[::2], values[1::2], strict=True))


def _slice(table: bytes, pair: tuple[int, int]) -> bytes:
    start, size = pair
    if start + size > len(table):
        raise OfficeRefused("The Word file points outside its table stream")
    return table[start : start + size]


def _pieces(clx: bytes, main_size: int) -> list[_Piece]:
    at = 0
    while at < len(clx) and clx[at] == 1:  # property lists before the piece table
        at += 3 + struct.unpack_from("<H", clx, at + 1)[0]
    if at >= len(clx) or clx[at] != 2:
        raise OfficeRefused("The Word file has no piece table")
    size = struct.unpack_from("<I", clx, at + 1)[0]
    plc = clx[at + 5 : at + 5 + size]
    count = (len(plc) - 4) // 12
    if len(plc) < size or count < 1:
        raise OfficeRefused("The Word piece table is cut off")
    positions = struct.unpack_from(f"<{count + 1}I", plc)
    if positions[-1] > main_size:  # more characters than the stream has bytes
        raise OfficeRefused("The Word piece table is damaged")
    pieces = []
    previous = 0
    for index in range(count):
        first, last = positions[index], positions[index + 1]
        fc = struct.unpack_from("<I", plc, (count + 1) * 4 + index * 8 + 2)[0]
        narrow = bool(fc & 0x40000000)
        start = (fc & 0x3FFFFFFF) // 2 if narrow else fc
        width = 1 if narrow else 2
        if first < previous or last < first or start + (last - first) * width > main_size:
            raise OfficeRefused("The Word piece table is damaged")
        previous = last
        pieces.append(_Piece(first, last, start, width))
    return pieces


def _text(main: bytes, pieces: list[_Piece], first: int, last: int) -> tuple[str, list[_Piece]]:
    """The characters `first` to `last` as UTF-16 units, one per position, and their pieces."""
    parts: list[str] = []
    used: list[_Piece] = []
    length = 0
    for piece in pieces:
        low, high = max(first, piece.first), min(last, piece.last)
        if low >= high:
            continue
        at = piece.at + (low - piece.first) * piece.width
        data = main[at : at + (high - low) * piece.width]
        if piece.width == 1:
            parts.append(data.decode("cp1252", errors="replace"))
        else:  # a surrogate pair stays two characters, so positions stay true
            parts.append("".join(map(chr, struct.unpack(f"<{len(data) // 2}H", data))))
        used.append(_Piece(length, length + high - low, at, piece.width))
        length += high - low
    return "".join(parts), used


def _without_fields(text: str) -> Iterator[tuple[int, str]]:
    """The characters outside field instructions, with their positions."""
    instructions: list[bool] = []  # for each open field: still in its instruction
    hidden = 0
    for position, char in enumerate(text):
        if char == "\x13":
            instructions.append(True)
            hidden += 1
        elif char == "\x14" and instructions and instructions[-1]:
            instructions[-1] = False
            hidden -= 1
        elif char == "\x15" and instructions:
            hidden -= instructions.pop()
        elif not hidden and char not in "\x14\x15":
            yield position, char


def _shown(chars: list[str]) -> str:
    text = "".join(chars).translate(_SHOWN)
    return text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")


def _blocks(text: str, pieces: list[_Piece], paragraphs: Paragraphs) -> str:
    blocks = Blocks()
    starts = [piece.first for piece in pieces]
    chars: list[str] = []
    for position, char in _without_fields(text):
        if char not in "\r\x07":
            chars.append(char)
            continue
        piece = pieces[bisect_right(starts, position) - 1]
        found = paragraphs.at(piece.at + (position - piece.first) * piece.width)
        line, chars = _shown(chars), []
        if char == "\x07" and found.row_end:
            blocks.end_row()
        elif char == "\x07":
            blocks.end_cell(line)
        elif found.in_table:
            blocks.cell_text(line)
        else:
            blocks.paragraph(line, found.level)
    blocks.paragraph(_shown(chars))
    return blocks.markdown()


def doc_markdown(body: bytes) -> str:
    file = Compound(body)
    main = file.stream("WordDocument")
    magic = struct.unpack_from("<H", main)[0] if len(main) >= 34 else 0
    if magic == _WORD_6:
        raise OfficeRefused("The file is Word 6 or 95, a format hearth does not read")
    if magic != _WORD:
        raise OfficeRefused("This is not a Word 97-2003 document")
    version, flags = struct.unpack_from("<H", main, 2)[0], struct.unpack_from("<H", main, 10)[0]
    if flags & _ENCRYPTED:
        raise OfficeEncrypted("The file is password-protected (encrypted)")
    if version < _WORD_97:
        raise OfficeRefused("The file is older than Word 97, a format hearth does not read")
    table = file.stream("1Table" if flags & _SECOND_TABLE else "0Table")
    counts, pairs = _pairs(main)
    pieces = _pieces(_slice(table, pairs[_PIECES]), len(main))
    paragraphs = Paragraphs(main, _slice(table, pairs[_PARAGRAPH_PAGES]))

    def part(first: int, count: int) -> str:
        text, used = _text(main, pieces, first, first + count)
        return _blocks(text, used, paragraphs)

    sections = [part(0, counts[_CCP_TEXT])]
    for index, title in _EXTRA:
        before = sum(counts[_CCP_TEXT : min(index, 6)]) + sum(counts[7:index])
        if index < len(counts) and counts[index] and (extra := part(before, counts[index])):
            sections.append(f"## {title}\n\n{extra}")
    return "\n\n".join(section for section in sections if section)
