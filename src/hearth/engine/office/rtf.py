"""An RTF file as Markdown: paragraphs, headings by outline level, and tables.

The file is read in one pass. Groups that hold no visible text (fonts, styles, pictures,
embedded objects, field instructions, headers) are skipped, and text bytes are decoded
with the code page of the font they are written in.
"""

from __future__ import annotations

import codecs
import re
from dataclasses import dataclass, replace

from hearth.engine.office.blocks import Blocks

_TOKEN = re.compile(
    rb"\\([a-zA-Z]{1,32})(-?\d{1,10})?[ ]?|\\'([0-9a-fA-F]{2})|\\([^a-zA-Z])|([{}])"
    rb"|([\r\n]+)|([^\\{}\r\n]+)",
    re.DOTALL,
)
# Destinations whose content is not the document's text. Any `\*` destination is one too.
_SKIPPED = frozenset(
    b"colortbl stylesheet listtable listoverridetable rsidtbl info pict objdata fldinst header "
    b"headerl headerr headerf footer footerl footerr footerf themedata datastore generator "
    b"xmlnstbl filetbl revtbl bkmkstart bkmkend".split()
)
# Font character sets and the code pages their bytes are in.
_CHARSETS = {
    77: 10000, 128: 932, 129: 949, 134: 936, 136: 950, 161: 1253, 162: 1254, 163: 1258,
    177: 1255, 178: 1256, 186: 1257, 204: 1251, 222: 874, 238: 1250,
}  # fmt: skip
_WORDS = {
    b"tab": " ", b"line": "\n", b"emdash": "\u2014", b"endash": "\u2013", b"bullet": "-",
    b"lquote": "\u2018", b"rquote": "\u2019", b"ldblquote": "\u201c", b"rdblquote": "\u201d",
    b"emspace": " ", b"enspace": " ",
}  # fmt: skip
_SYMBOLS = {b"~": " ", b"_": "-", b"\\": "\\", b"{": "{", b"}": "}"}
_MAX_DEPTH = 1000


@dataclass(frozen=True, slots=True)
class _Group:
    skip: bool = False
    font_table: bool = False
    font: int | None = None
    fallback: int = 1  # `\ucN`: how many characters follow a `\u` for readers without it


@dataclass(frozen=True, slots=True)
class _Outside:
    """The text around a footnote, put aside while the footnote is read."""

    depth: int
    text: list[str]
    in_table: bool
    level: int


class _Reader:
    def __init__(self) -> None:
        self.blocks = Blocks()
        self.group = _Group()
        self.stack: list[_Group] = []
        self.text: list[str] = []
        self.raw = bytearray()
        self.fonts: dict[int, int] = {}
        self.default_page = 1252
        self.default_font = 0
        self.in_table = False
        self.level = 0
        self.to_skip = 0
        self.outside: _Outside | None = None
        self.notes: list[str] = []

    def flush(self) -> None:
        """Decode the bytes held, with the current font's code page."""
        if not self.raw:
            return
        font = self.group.font if self.group.font is not None else self.default_font
        page = self.fonts.get(font, self.default_page)
        name = "mac_roman" if page == 10000 else f"cp{page}"
        try:
            codecs.lookup(name)
        except LookupError:
            name = "cp1252"
        self.text.append(self.raw.decode(name, errors="replace"))
        self.raw.clear()

    def take(self) -> str:
        self.flush()
        text = "".join(self.text)
        self.text = []
        # `\u` gives UTF-16 units: join the pairs.
        return text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")

    def add_bytes(self, data: bytes) -> None:
        skipped = min(self.to_skip, len(data))
        self.to_skip -= skipped
        if not self.group.skip:
            self.raw += data[skipped:]

    def add(self, text: str) -> None:
        if not self.group.skip:
            self.flush()
            self.text.append(text)

    def end_paragraph(self) -> None:
        if self.outside:  # a footnote's paragraphs make one line
            self.add(" ")
        elif self.in_table:
            self.blocks.cell_text(self.take())
        else:
            self.blocks.paragraph(self.take(), self.level)

    def enter_group(self) -> None:
        self.flush()
        self.to_skip = 0
        if len(self.stack) >= _MAX_DEPTH:
            raise ValueError("RTF groups are nested too deeply")
        self.stack.append(self.group)

    def leave_group(self) -> None:
        self.flush()
        self.to_skip = 0
        if self.stack:
            self.group = self.stack.pop()
        if self.outside and len(self.stack) < self.outside.depth:
            self.end_footnote(self.outside)

    def start_footnote(self) -> None:
        self.flush()
        if not self.outside and not self.group.skip:
            self.outside = _Outside(len(self.stack), self.text, self.in_table, self.level)
            self.text = []

    def end_footnote(self, outside: _Outside) -> None:
        note = " ".join(self.take().split())
        self.text, self.in_table, self.level = outside.text, outside.in_table, outside.level
        self.outside = None
        if note:
            self.notes.append(f"[{len(self.notes) + 1}] {note}")
            self.text.append(f"[{len(self.notes)}]")

    def word(self, word: bytes, number: int | None) -> None:
        if word == b"fonttbl":
            self.group = replace(self.group, skip=True, font_table=True)
        elif word == b"footnote":
            self.start_footnote()
        elif word in _SKIPPED:
            self.group = replace(self.group, skip=True)
        elif word == b"f" and number is not None:
            self.flush()
            self.group = replace(self.group, font=number)
        elif word in {b"fcharset", b"cpg"} and self.group.font is not None:
            page = number if word == b"cpg" else _CHARSETS.get(number or 0)
            if page:
                self.fonts[self.group.font] = page
        elif word == b"ansicpg" and number:
            self.default_page = number
        elif word == b"deff" and number is not None:
            self.default_font = number
        elif word == b"mac":
            self.default_page = 10000
        elif word == b"uc" and number is not None:
            self.group = replace(self.group, fallback=max(0, number))
        elif word == b"u" and number is not None:
            self.add(chr(number % 0x10000))
            self.to_skip = self.group.fallback
        elif self.group.skip:
            return
        else:
            self.layout(word, number)

    def layout(self, word: bytes, number: int | None) -> None:
        if word in _WORDS:
            self.add(_WORDS[word])
        elif word in {b"par", b"sect", b"page"}:
            self.end_paragraph()
        elif word == b"pard":
            self.in_table, self.level = False, 0
        elif word == b"intbl":
            self.in_table = True
        elif word == b"outlinelevel" and number is not None and 0 <= number < 9:
            self.level = number + 1
        elif word == b"cell":
            self.blocks.end_cell(self.take())
        elif word == b"row":
            self.blocks.end_row()
            self.in_table = False
        elif word in {b"nestcell", b"nestrow"}:
            self.add(" ")


def rtf_markdown(body: bytes) -> str:  # noqa: PLR0912 - one branch per kind of token
    reader = _Reader()
    position = 0
    while position < len(body):
        match = _TOKEN.match(body, position)
        if match is None:  # a lone backslash at the end
            break
        position = match.end()
        word, number, hexed, symbol, brace, _, plain = match.groups()
        if word == b"bin":
            position += max(0, int(number or 0))
        elif word is not None:
            if reader.to_skip:
                reader.to_skip -= 1
            else:
                reader.word(word, None if number is None else int(number))
        elif hexed is not None:
            reader.add_bytes(bytes([int(hexed, 16)]))
        elif brace == b"{":
            reader.enter_group()
        elif brace == b"}":
            reader.leave_group()
        elif plain is not None:
            reader.add_bytes(plain)
        elif symbol == b"*":
            reader.group = replace(reader.group, skip=True)
        elif symbol in {b"\r", b"\n"}:
            reader.word(b"par", None)
        elif symbol is not None:
            reader.add(_SYMBOLS.get(symbol, ""))
    if reader.outside:  # the file ends inside a footnote
        reader.end_footnote(reader.outside)
    reader.end_paragraph()
    if reader.notes:
        reader.blocks.paragraph("Footnotes", level=2)
        for note in reader.notes:
            reader.blocks.paragraph(note)
    return reader.blocks.markdown()
