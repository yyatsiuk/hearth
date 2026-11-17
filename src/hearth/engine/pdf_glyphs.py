"""Read a page's characters from PDFium as positioned glyphs in content order."""

import ctypes
import math
import re
from collections import Counter
from itertools import pairwise
from typing import Any

import pypdfium2.raw as pdfium_c

from hearth.engine.pdf_frame import Frame
from hearth.engine.pdf_layout import Glyph, Style
from hearth.engine.pdf_shapes import Matrix, page_objects
from hearth.engine.pdf_structure import monospaced

_SUBSET = re.compile(r"^[A-Z]{6}\+")
# Descriptor flags (PDF 32000-1, table 121) and their MuPDF span-flag equivalents.
_FIXED, _SERIF, _ITALIC, _FORCE_BOLD = 1, 2, 64, 1 << 18
# Font names that mark weight or fixed pitch when the descriptor does not (pdf-arxiv's
# SFTT1000, TeX's CMBX bold extended).
_BOLD_NAME = re.compile(r"bold|black|heavy|^cm\w*?b(?:x|sy|\d)", re.IGNORECASE)
_MONO_NAME = re.compile(r"tt\d", re.IGNORECASE)
_HYPHENS = {0x02, 0xFFFE}  # PDFium's marks for a hyphen that ends a line.
_HIGH, _LOW, _END = 0xD800, 0xDC00, 0xE000  # UTF-16 surrogate halves.
# TeX's math symbol fonts (OMS encoding). PDFium maps their glyph names only where the Adobe
# list knows them and falls back to the raw code, so "⟨x⟩" read as "hxi" (pdf-mapreduce).
_TEX_SYMBOL_FONT = re.compile(r"^CMB?SY\d+$")
_OMS = (
    "−⋅×∗÷⋄±∓⊕⊖⊗⊘⊙◯∘•≍≡⊆⊇≤≥⪯⪰∼≈⊂⊃≪≫≺≻←→↑↓↔↗↘≃⇐⇒⇑⇓⇔↖↙∝"  # noqa: RUF001
    "′∞∈∋△▽\u0338↦∀∃¬∅ℜℑ⊤⊥ℵABCDEFGHIJKLMNOPQRSTUVWXYZ∪∩⊎∧∨"  # noqa: RUF001
    "⊢⊣⌊⌋⌈⌉{}⟨⟩|‖↕⇕\\≀√⨿∇∫⊔⊓⊑⊒§†‡¶♣♢♡♠"
)
_EMPTY = 0.01  # Points; a character box narrower than this has no advance of its own.
_ACROSS = 0.999  # A writing direction this close to left-to-right is horizontal.
_SPACE_WIDTH = 0.25  # Sizes; a typical word space, for spaces whose width PDFium hides.
_ASCENT, _DESCENT = 0.8, 0.2  # Sizes above and below the baseline for those spaces.

Info = tuple[int, float, float, float]  # Style, size and unit writing direction.


def _flags(name: str, descriptor: int) -> int:
    descriptor = max(descriptor, 0)
    flags = 2 if descriptor & _ITALIC else 0
    flags |= 4 if descriptor & _SERIF else 0
    flags |= 8 if descriptor & _FIXED or _MONO_NAME.search(name) else 0
    flags |= 16 if descriptor & _FORCE_BOLD or _BOLD_NAME.search(name) else 0
    return flags


def _address(handle: Any) -> int | None:
    value = ctypes.cast(handle, ctypes.c_void_p).value
    return int(value) if value is not None else None


class Styles:
    """Fonts seen in the document, by PDFium font handle."""

    def __init__(self) -> None:
        self.styles: list[Style] = []
        self.tex_symbols: set[int] = set()  # Styles in a TeX math symbol font.
        self.fixed: set[int] = set()  # Styles in a fixed-width font.
        self._index: dict[int | None, int] = {}
        self._buffer = ctypes.create_string_buffer(256)

    def of(self, font: Any) -> int:
        key = _address(font)
        if (found := self._index.get(key)) is not None:
            return found
        name = ""
        if font and pdfium_c.FPDFFont_GetBaseFontName(font, self._buffer, len(self._buffer)):
            name = _SUBSET.sub("", self._buffer.value.decode("utf-8", errors="replace"))
        descriptor = int(pdfium_c.FPDFFont_GetFlags(font)) if font else 0
        self.styles.append(Style(name, _flags(name, descriptor)))
        self._index[key] = len(self.styles) - 1
        if _TEX_SYMBOL_FONT.match(name):
            self.tex_symbols.add(self._index[key])
        if monospaced(name, self.styles[-1].flags):
            self.fixed.add(self._index[key])
        return self._index[key]


def _info(handle: Any, linear: Matrix, frame: Frame, styles: Styles) -> Info:
    font_size = ctypes.c_float(1.0)
    pdfium_c.FPDFTextObj_GetFontSize(handle, font_size)
    a, b, c, d = linear[:4]
    # The font size is often 1 with the scale in the text matrix (RFC 9110), so combine both.
    size = abs(font_size.value) * math.sqrt(abs(a * d - b * c))
    dx, dy = frame.vector(a, b)
    length = math.hypot(dx, dy) or 1.0
    return styles.of(pdfium_c.FPDFTextObj_GetFont(handle)), size, dx / length, dy / length


def _char_info(textpage: Any, index: int, handle: Any, frame: Frame, styles: Styles) -> Info:
    m = pdfium_c.FS_MATRIX(1, 0, 0, 1, 0, 0)
    pdfium_c.FPDFText_GetMatrix(textpage, index, m)
    return _info(handle, (m.a, m.b, m.c, m.d, 0.0, 0.0), frame, styles)


# The text object of a character, as a plain address: identity checks per character are
# the hot loop, and a pointer result would need a ctypes cast for each one.
_TEXT_OBJECT = ctypes.cast(
    pdfium_c.FPDFText_GetTextObject,
    ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int),
)


def _chars(
    textpage: Any, frame: Frame, styles: Styles, order: dict[int | None, int]
) -> list[tuple[int, Glyph]]:
    """Each character PDFium reports, with the content-order rank of its text object."""
    rect = pdfium_c.FS_RECTF()
    x, y = ctypes.c_double(), ctypes.c_double()
    page_address = _address(textpage)
    width, height = frame.width, frame.height
    objects: dict[int, Info] = {}
    found: list[tuple[int, Glyph]] = []
    rank = 0
    gap = False
    count = pdfium_c.FPDFText_CountChars(textpage)
    paired = -1  # The low half of a surrogate pair already joined to the character before.
    for index in range(count):
        if index == paired:
            continue
        key = _TEXT_OBJECT(page_address, index)
        if not key:
            # PDFium's own spaces and line breaks; a space is a hint, as below.
            gap = gap or pdfium_c.FPDFText_GetUnicode(textpage, index) == 0x20
            continue
        info = objects.get(key)
        if info is None:
            handle = pdfium_c.FPDFText_GetTextObject(textpage, index)
            info = objects[key] = _char_info(textpage, index, handle, frame, styles)
        rank = order.get(key, rank)
        pdfium_c.FPDFText_GetLooseCharBox(textpage, index, rect)
        box = frame.box(rect.left, rect.bottom, rect.right, rect.top)
        if box[2] < 0 or box[3] < 0 or box[0] > width or box[1] > height:
            continue  # Text outside the page box is not visible.
        pdfium_c.FPDFText_GetCharOrigin(textpage, index, x, y)
        code = pdfium_c.FPDFText_GetUnicode(textpage, index)
        if code == 0x20 and rect.right - rect.left < _EMPTY:
            # A space PDFium inferred has no width. Layout decides word spaces itself; one PDFium
            # generated at a word gap is a hint where glyph overhang hides the gap, while one it
            # read from TJ kerning is not (pdf-arxiv "PE(pos,2i)").
            gap = gap or bool(pdfium_c.FPDFText_IsGenerated(textpage, index))
            continue
        if _HIGH <= code < _LOW and index + 1 < count:
            # PDFium reports a character beyond U+FFFF (math italic and bold letters) as two
            # UTF-16 halves; apart they cannot be encoded and the whole parse fails.
            low = pdfium_c.FPDFText_GetUnicode(textpage, index + 1)
            if _LOW <= low < _END:
                code = 0x10000 + ((code - _HIGH) << 10) + (low - _LOW)
                paired = index + 1
        style, size, dx, dy = info
        text = _text(textpage, index, code, style in styles.tex_symbols)
        origin_x, origin_y = frame.point(x.value, y.value)
        glyph = Glyph(text, *box, origin_x, origin_y, size, style, dx, dy, gap=gap)
        found.append((rank, glyph))
        gap = False
    return _space_runs(found, styles.fixed)


def _text(textpage: Any, index: int, code: int, tex_symbol: bool) -> str:
    if (
        tex_symbol
        and code < len(_OMS)
        and (code < 0x20 or pdfium_c.FPDFText_HasUnicodeMapError(textpage, index))
    ):
        code = ord(_OMS[code])
    if code in _HYPHENS:
        return "-"
    # A surrogate left unpaired is a broken ToUnicode map; it cannot be written as UTF-8.
    return chr(code) if 0 < code < 0x110000 and not _HIGH <= code < _END else "\ufffd"


def _pitches(chars: list[tuple[int, Glyph]], ranks: set[int]) -> dict[int, float]:
    """The most common step from one character to the next on a line, for these objects."""
    steps: dict[int, Counter[float]] = {rank: Counter() for rank in ranks}
    for (rank, glyph), (after_rank, after) in pairwise(chars):
        if (
            rank in steps
            and rank == after_rank
            and abs(after.oy - glyph.oy) < _EMPTY
            and after.ox > glyph.ox
        ):
            steps[rank][round(after.ox - glyph.ox, 2)] += 1
    return {rank: counts.most_common(1)[0][0] for rank, counts in steps.items() if counts}


def _run_ends(chars: list[tuple[int, Glyph]], fixed: set[int]) -> list[int]:
    """Indexes of characters that follow a space in the same fixed-width object and line."""
    return [
        index + 1
        for index, ((rank, glyph), (after_rank, after)) in enumerate(pairwise(chars))
        if glyph.text == " "
        and glyph.style in fixed
        and rank == after_rank
        and glyph.x1 - glyph.x0 > _EMPTY
        and after.dx > _ACROSS
        and abs(after.oy - glyph.oy) < _EMPTY
    ]


def _space_runs(chars: list[tuple[int, Glyph]], fixed: set[int]) -> list[tuple[int, Glyph]]:
    """Restore runs of spaces: PDFium keeps the first space of a run and drops the rest, which
    loses the columns of fixed-width code and ABNF (RFC 9110 "Expect =      #expectation").
    Only fixed-width text counts: elsewhere a space before a jump to the next table cell is
    a single space (pdf-dynamo Table 1)."""
    ends = _run_ends(chars, fixed)
    if not ends:
        return chars
    pitches = _pitches(chars, {chars[end][0] for end in ends})
    result = list(chars[: ends[0]])
    for end, after in zip(ends, [*ends[1:], len(chars)], strict=True):
        rank, glyph = chars[end]
        space = chars[end - 1][1]
        width = space.x1 - space.x0
        # Fixed-width text with character spacing steps further than a space is wide.
        pitch = pitches.get(rank, width)
        pitch = pitch if width <= pitch < 2 * width else width
        missing = round((glyph.ox - space.ox) / pitch) - 1
        result.extend(
            (rank, space._replace(x0=space.x0 + step, x1=space.x1 + step, ox=space.ox + step))
            for step in (i * pitch for i in range(1, missing + 1))
        )
        result.extend(chars[end:after])
    return result


def _blank(handle: Any, matrix: Matrix, frame: Frame, styles: Styles) -> Glyph | None:
    """A space for a whitespace-only text object, which PDFium leaves out of its text page.

    Such objects carry the gaps between table cells and around math operators that are too
    narrow to read as spaces by position alone (pdf-nist-aes); MuPDF kept them as characters.
    Only objects with empty bounds qualify: a dropped object with ink is not whitespace.
    """
    left, bottom, right, top = (ctypes.c_float() for _ in range(4))
    if not pdfium_c.FPDFPageObj_GetBounds(handle, left, bottom, right, top):
        return None
    if right.value - left.value > _EMPTY or top.value - bottom.value > _EMPTY:
        return None
    style, size, dx, dy = _info(handle, matrix, frame, styles)
    ox, oy = frame.point(matrix[4], matrix[5])
    ex, ey = ox + dx * size * _SPACE_WIDTH, oy + dy * size * _SPACE_WIDTH
    box = (
        min(ox, ex),
        min(oy, ey) - size * _ASCENT,
        max(ox, ex),
        max(oy, ey) + size * _DESCENT,
    )
    if frame.outside(box):
        return None
    return Glyph(" ", *box, ox, oy, size, style, dx, dy)


def page_glyphs(page: Any, textpage: Any, frame: Frame, styles: Styles) -> list[Glyph]:
    """The page's characters in content order, including whitespace-only text objects."""
    texts = [(h, m) for h, kind, m in page_objects(page) if kind == pdfium_c.FPDF_PAGEOBJ_TEXT]
    order = {_address(handle): rank for rank, (handle, _) in enumerate(texts)}
    chars = _chars(textpage, frame, styles, order)
    seen = {rank for rank, _ in chars}
    blanks = [
        (rank, glyph)
        for rank, (handle, matrix) in enumerate(texts)
        if rank not in seen and (glyph := _blank(handle, matrix, frame, styles))
    ]
    merged: list[Glyph] = []
    pending = 0
    for rank, glyph in chars:
        while pending < len(blanks) and blanks[pending][0] < rank:
            merged.append(blanks[pending][1])
            pending += 1
        merged.append(glyph)
    merged.extend(glyph for _, glyph in blanks[pending:])
    return merged
