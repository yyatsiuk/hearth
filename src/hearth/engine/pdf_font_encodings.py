"""Read the painted byte at a suspect character without relying on its ToUnicode value.

Two different codes in the same font can both map to ±. In a temporary copy of just that
page, label the byte codes whose named glyphs contradict the map. PDFium locates those
labels at the painted positions.
"""

import ctypes
import logging
from collections import Counter
from collections.abc import Iterator
from contextlib import closing
from functools import cached_property
from io import BytesIO
from typing import Any

import pypdfium2 as pdfium
from pypdf import PdfReader, PdfWriter
from pypdf._cmap import get_encoding
from pypdf.errors import PyPdfError
from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, NameObject
from pypdfium2 import raw

from hearth.engine.pdf_font_codes import ENCODINGS, GLYPHS, NAMES, SUSPECTS
from hearth.engine.pdf_frame import Frame
from hearth.engine.pdf_layout import Glyph

logger = logging.getLogger(__name__)
_STANDARD_FACES = {
    "Times-Roman",
    "Times-Bold",
    "Times-Italic",
    "Times-BoldItalic",
    *(
        family + suffix
        for family in ("Helvetica", "Courier")
        for suffix in ("", "-Bold", "-Oblique", "-BoldOblique")
    ),
}
_Position = tuple[float, ...]


def _encoding_codes(encoding: object, default: str) -> dict[int, int]:
    if isinstance(encoding, str):
        return ENCODINGS.get(encoding, {})
    if not isinstance(encoding, DictionaryObject):
        return {}
    codes = ENCODINGS.get(str(encoding.get("/BaseEncoding", default)), {}).copy()
    differences = encoding.get("/Differences")
    if differences is None:
        return codes
    entries = differences.get_object()
    if not isinstance(entries, ArrayObject):
        return {}
    code = -1
    for entry in entries:
        if isinstance(entry, int):
            code = entry
        elif isinstance(entry, str) and 0 <= code < 256:
            codes.pop(code, None)
            if entry in NAMES:
                codes[code] = NAMES[entry]
            code += 1
        else:
            return {}
    return codes


def _painted_codes(font: DictionaryObject) -> dict[int, int]:
    if font.get("/Subtype") not in ("/Type1", "/MMType1", "/TrueType"):
        return {}
    # The twelve Latin Standard 14 fonts have a defined built-in encoding. Other faces
    # (including embedded impostors with the same name) need their own named encoding.
    descriptor = font.get("/FontDescriptor")
    descriptor = descriptor.get_object() if descriptor is not None else None
    embedded = isinstance(descriptor, DictionaryObject) and any(
        key in descriptor for key in ("/FontFile", "/FontFile2", "/FontFile3")
    )
    core_face = (
        font.get("/Subtype") == "/Type1" and str(font.get("/BaseFont", ""))[1:] in _STANDARD_FACES
    )
    default = "/StandardEncoding" if core_face and not embedded else ""
    # Indexing resolves an indirect encoding dictionary; dict.get() returns its reference.
    encoding = font["/Encoding"] if "/Encoding" in font else default  # noqa: SIM401
    codes = _encoding_codes(encoding, default)
    if "/FontDescriptor" not in font:
        return codes
    if not isinstance(descriptor, DictionaryObject):
        return {}
    # A subset can contain opaque or entirely different outlines. Require the advertised
    # glyph name in the embedded face as well as in the code-to-glyph encoding.
    if embedded or "/CharSet" in descriptor:
        names = str(descriptor.get("/CharSet", "")).split("/")
        present = {NAMES["/" + name] for name in names if "/" + name in NAMES}
        return {code: kind for code, kind in codes.items() if kind in present}
    return codes


def _conflicts(font: DictionaryObject) -> dict[int, int]:
    if "/ToUnicode" not in font or not (painted := _painted_codes(font)):
        return {}
    # Only an explicit map to that glyph's StandardEncoding slot is evidence of this bug.
    _, mapped = get_encoding(font)
    return {code: slot for code, slot in painted.items() if mapped.get(chr(code)) == chr(slot)}


def _resources(group: DictionaryObject, name: str) -> Iterator[DictionaryObject]:
    if name in group and isinstance(entries := group[name], DictionaryObject):
        for key in entries:
            if isinstance(value := entries[key], DictionaryObject):
                yield value


def _fonts(page: DictionaryObject) -> Iterator[DictionaryObject]:
    pending = [page]
    seen: set[int] = set()
    while pending:
        obj = pending.pop()
        if id(obj) in seen or "/Resources" not in obj:
            continue
        seen.add(id(obj))
        resources = obj["/Resources"]
        if isinstance(resources, DictionaryObject):
            yield from _resources(resources, "/Font")
            pending.extend(
                f for f in _resources(resources, "/XObject") if f.get("/Subtype") == "/Form"
            )


def _label_conflicts(writer: PdfWriter, page: DictionaryObject, marker: int) -> bool:
    changed = False
    for font in _fonts(page):
        codes = _conflicts(font)
        if not codes:
            continue
        labels = b"".join(b"<%04X>" % (marker + codes.get(i, 0)) for i in range(256))
        cmap = DecodedStreamObject()
        cmap.set_data(
            b"begincmap\n1 begincodespacerange\n<00> <FF>\nendcodespacerange\n"
            + b"1 beginbfrange\n<00><FF>["
            + labels
            + b"]\nendbfrange\nendcmap"
        )
        font[NameObject("/ToUnicode")] = writer._add_object(cmap)
        changed = True
    return changed


def _ink_matches(textpage: Any, i: int, slot: int, rect: Any, baseline: float) -> bool:
    # Independent bounds catch substituted faces that draw a complete letter or sign
    # under a misleading accent/dash name. Use the font and explicit map for other names.
    if slot not in (177, 208, 194, 200):
        return True
    left, right, bottom, top = (ctypes.c_double() for _ in range(4))
    if not raw.FPDFText_GetCharBox(textpage, i, left, right, bottom, top):
        return False
    w, h = right.value - left.value, top.value - bottom.value
    if slot in (177, 208):
        return min(w, h) > 0 and max(w, h) >= 3 * min(w, h)
    height = float(rect.top - rect.bottom)
    return 0 < h < 0.4 * height and bottom.value > baseline + 0.3 * height


def _labels(textpage: Any, frame: Frame, marker: int) -> dict[_Position, int]:
    rect = raw.FS_RECTF()
    x, y = ctypes.c_double(), ctypes.c_double()
    result: dict[_Position, int] = {}
    for i in range(raw.FPDFText_CountChars(textpage)):
        slot = raw.FPDFText_GetUnicode(textpage, i) - marker
        if slot not in GLYPHS:
            continue
        if (
            raw.FPDFText_GetCharOrigin(textpage, i, x, y)
            and raw.FPDFText_GetLooseCharBox(textpage, i, rect)
            and _ink_matches(textpage, i, slot, rect, y.value)
        ):
            box = frame.box(rect.left, rect.bottom, rect.right, rect.top)
            pos = (*box, *frame.point(x.value, y.value))
            result[pos] = 0 if pos in result else slot
    return result


def _position(glyph: Glyph) -> _Position:
    return (glyph.x0, glyph.y0, glyph.x1, glyph.y1, glyph.ox, glyph.oy)


class FontEncodings:
    def __init__(self, body: bytes) -> None:
        self.body = body
        self._checked: dict[int, tuple[DictionaryObject, bool]] = {}

    @cached_property
    def reader(self) -> PdfReader:
        return PdfReader(BytesIO(self.body))

    def _has_conflicts(self, font: DictionaryObject) -> bool:
        # Most pages share their fonts. A true è or ± in ordinary text never warrants
        # a second PDFium read if the encoding and the Unicode map agree.
        if id(font) not in self._checked:
            self._checked[id(font)] = (font, bool(_conflicts(font)))
        return self._checked[id(font)][1]

    def _positions(self, number: int, frame: Frame, marker: int) -> dict[_Position, int]:
        source = self.reader.pages[number]
        if not any(self._has_conflicts(f) for f in _fonts(source)):
            return {}
        writer = PdfWriter()
        page = writer.add_page(source, excluded_keys=["/Annots", "/B", "/AA"])
        if not _label_conflicts(writer, page, marker):
            return {}
        data = BytesIO()
        writer.write(data)
        with closing(pdfium.PdfDocument(data.getvalue())) as doc, closing(doc[0]) as probe:
            textpage = probe.get_textpage()
            try:
                return _labels(textpage, frame, marker)
            finally:
                textpage.close()

    def recover(self, number: int, frame: Frame, glyphs: list[Glyph]) -> list[Glyph]:
        # Untouched fonts may use private Unicode values themselves. None of the
        # labels in the probe can already occur in the original visible text.
        used = {ord(g.text) for g in glyphs if len(g.text) == 1 and "\ue000" <= g.text <= "\uf8ff"}
        marker = next(
            (m for m in range(0xE000, 0xF800, 256) if all(m + slot not in used for slot in GLYPHS)),
            None,
        )
        if marker is None:
            return glyphs
        try:
            labels = self._positions(number, frame, marker)
        except (
            PyPdfError,
            pdfium.PdfiumError,
            KeyError,
            ValueError,
            TypeError,
            IndexError,
            OverflowError,
            RecursionError,
        ) as exc:
            logger.debug("Cannot verify font encodings on PDF page %d: %s", number + 1, exc)
            return glyphs
        if not labels:
            return glyphs
        # Do not transfer evidence between two glyphs overprinted at the same origin and box.
        counts = Counter(pos for g in glyphs if (pos := _position(g)) in labels)
        return [
            g._replace(text=GLYPHS[ord(g.text)][1])
            if g.text in SUSPECTS
            and counts[pos := _position(g)] == 1
            and labels[pos] == ord(g.text)
            else g
            for g in glyphs
        ]
