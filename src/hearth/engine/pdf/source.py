"""All PDFium access: open a PDF and read pages as library-neutral, top-left positioned data.

PDFium is not thread-safe; callers run this inside the dedicated parser subprocess.
"""

import ctypes
import logging
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from io import BytesIO
from typing import TYPE_CHECKING, Any

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

from hearth.engine.pdf.accents import compose_accents
from hearth.engine.pdf.font_codes import SUSPECTS
from hearth.engine.pdf.frame import Frame
from hearth.engine.pdf.gap import FileWithGap
from hearth.engine.pdf.glyphs import Styles, page_glyphs
from hearth.engine.pdf.layout import Glyph, text_blocks
from hearth.engine.pdf.outline import OutlineEntry
from hearth.engine.pdf.shapes import Shape, page_shapes
from hearth.engine.pdf.structure import TextBlock

if TYPE_CHECKING:
    from PIL.Image import Image

    from hearth.engine.pdf.font_encodings import FontEncodings

logger = logging.getLogger(__name__)

_HEAD = 1024  # The header may follow up to 1 KiB of junk, as readers allow.
_TAIL = 2048  # A complete file ends with %%EOF; readers look for it near the end.
# The trailer's startxref clause is the last thing before %%EOF, so a file that ends in it, or
# in a damaged marker ("%%EO" on a publisher's factsheets, 2026-12-08), lost nothing.
_TRAILER_END = re.compile(rb"startxref\s+\d+\s*(?:%(?:%(?:E(?:OF?)?)?)?)?\s*\Z")
# A scan stamped with a text line (a court filing header, a Bates number) still has a text
# layer; this few words over an image covering half the page reads as a scanned page.
_THIN_WORDS = 20
_COVER = 0.5
_MAX_PIXELS = 12_000_000  # A poster-sized page renders at a lower resolution, not 1 GB.


@dataclass(frozen=True, slots=True)
class Rejected:
    kind: str  # A Document block kind: invalid_pdf or pdf_encrypted.
    reason: str


@dataclass(frozen=True, slots=True)
class PageContent:
    width: float
    blocks: tuple[TextBlock, ...]
    shapes: tuple[Shape, ...]  # Read only when the page has text.
    links: tuple[str, ...]  # http(s) link targets.
    scanned: bool = False  # A few words of text over an image that fills most of the page.
    height: float = 0.0  # Physical height for testing whether a table reaches a page break.


@dataclass(frozen=True, slots=True)
class Raster:
    """A page rendered to 8-bit grey pixels, top row first, as it is displayed."""

    pixels: bytes
    width: int
    height: int
    stride: int  # Bytes per row.
    scale: float  # Pixels per PDF point.


def _frame(page: Any) -> Frame:
    left, bottom, right, top = page.get_cropbox()
    turns = (int(page.get_rotation()) // 90) % 4
    return Frame(float(left), float(bottom), float(right), float(top), turns)


def _links(page: Any, document: Any) -> tuple[str, ...]:
    position = ctypes.c_int(0)
    link = pdfium_c.FPDF_LINK()
    found: list[str] = []
    while pdfium_c.FPDFLink_Enumerate(page, position, link):
        action = pdfium_c.FPDFLink_GetAction(link)
        if not action or pdfium_c.FPDFAction_GetType(action) != pdfium_c.PDFACTION_URI:
            continue
        size = pdfium_c.FPDFAction_GetURIPath(document, action, None, 0)
        buffer = ctypes.create_string_buffer(size)
        pdfium_c.FPDFAction_GetURIPath(document, action, buffer, size)
        uri = buffer.value.decode("utf-8", errors="replace")
        if uri.startswith(("http://", "https://")):
            found.append(uri)
    return tuple(found)


def _has_image(handle: Any) -> bool:
    kind = pdfium_c.FPDFPageObj_GetType(handle)
    if kind == pdfium_c.FPDF_PAGEOBJ_IMAGE:
        return True
    if kind != pdfium_c.FPDF_PAGEOBJ_FORM:
        return False
    # Stamping tools wrap the scanned page in a form object and draw their text beside it.
    count = pdfium_c.FPDFFormObj_CountObjects(handle)
    return any(_has_image(pdfium_c.FPDFFormObj_GetObject(handle, i)) for i in range(count))


def _image_cover(page: Any, frame: Frame) -> float:
    """The largest share of the visible page that one image (or form holding one) covers."""
    area = frame.width * frame.height
    largest = 0.0
    for index in range(pdfium_c.FPDFPage_CountObjects(page)):
        handle = pdfium_c.FPDFPage_GetObject(page, index)
        if not _has_image(handle):
            continue
        edges = [ctypes.c_float() for _ in range(4)]
        if not pdfium_c.FPDFPageObj_GetBounds(handle, *edges):
            continue
        x0, y0, x1, y1 = frame.box(*(edge.value for edge in edges))
        across = min(x1, frame.width) - max(x0, 0)
        down = min(y1, frame.height) - max(y0, 0)
        if across > 0 and down > 0 and area > 0:
            largest = max(largest, across * down / area)
    return largest


def _thin(blocks: tuple[TextBlock, ...]) -> bool:
    """Some text, but fewer than _THIN_WORDS words; stops counting at the first full block."""
    words = 0
    for block in blocks:
        words += len(block.text.split())
        if words >= _THIN_WORDS:
            return False
    return words > 0


def _scanned(page: Any, frame: Frame, blocks: tuple[TextBlock, ...]) -> bool:
    return _thin(blocks) and _image_cover(page, frame) >= _COVER


def _dest_y(dest: Any) -> float | None:
    """The destination's top edge in PDF space (measured up from the bottom), if it has one."""
    mode, view = dest.get_view()
    if mode == pdfium_c.PDFDEST_VIEW_XYZ:
        has_x, has_y, has_zoom = (ctypes.c_int() for _ in range(3))
        x, y, zoom = (ctypes.c_float() for _ in range(3))
        located = pdfium_c.FPDFDest_GetLocationInPage(dest, has_x, has_y, has_zoom, x, y, zoom)
        return float(y.value) if located and has_y.value else None
    if mode in (pdfium_c.PDFDEST_VIEW_FITH, pdfium_c.PDFDEST_VIEW_FITBH) and view:
        return float(view[0])
    if mode == pdfium_c.PDFDEST_VIEW_FITR and len(view) == 4:
        return float(view[3])
    return None


class PdfSource:
    """An open PDF. Pages are read one at a time and closed after reading."""

    def __init__(self, document: Any, body: bytes, gap: FileWithGap | None = None) -> None:
        self._document = document
        self._body = body
        self._gap = gap
        self._encodings: FontEncodings | None = None
        self._font_inspection_failed = False
        self._styles = Styles()
        self.page_count = len(document)

    @property
    def title(self) -> str | None:
        return str(self._document.get_metadata_value("Title")).strip() or None

    @property
    def missed(self) -> int:
        """How often a read wanted a part of the file that has not arrived."""
        return self._gap.missed if self._gap else 0

    @property
    def fonts_unreadable(self) -> bool:
        """Whether font inspection failed, so that the rest of the read uses PDFium's glyphs."""
        return self._font_inspection_failed

    def outline(self, pages: range) -> tuple[OutlineEntry, ...]:
        """Every bookmark; destinations are located only on the pages that will be read."""
        entries = []
        frames: dict[int, Frame] = {}
        for bookmark in self._document.get_toc():
            dest = bookmark.get_dest()
            page = dest.get_index() if dest is not None else None
            y = None
            # Loading a page to find its frame cost 13 s for every bookmarked page of a
            # 2,953-page manual (Django's PDF, 2026-11-17); pages not read need no position.
            if page is not None and page in pages and 0 <= page < self.page_count:
                if page not in frames:
                    frames[page] = self._frame(page)
                if (top := _dest_y(dest)) is not None:
                    frame = frames[page]
                    y = frame.point(frame.left, top)[1]
            entries.append(OutlineEntry(bookmark.level + 1, bookmark.get_title(), page, y))
        return tuple(entries)

    def labelled(self, pages: list[int]) -> tuple[int, ...]:
        """Positions (from 1) whose page label is one of these numbers and is not the position."""
        if not pages:
            return ()
        labels: dict[str, int] = {}
        for index in range(self.page_count):
            labels.setdefault(self._document.get_page_label(index), index + 1)
        return tuple(at for p in pages if (at := labels.get(str(p))) and at != p)

    def _frame(self, number: int) -> Frame:
        page = self._document[number]
        try:
            return _frame(page)
        finally:
            page.close()

    def _recover_glyphs(self, number: int, frame: Frame, glyphs: list[Glyph]) -> list[Glyph]:
        if self._font_inspection_failed or not any(g.text in SUSPECTS for g in glyphs):
            return glyphs
        # PDFium has already read this page. Keep its glyphs if the optional inspector
        # fails to load or handle the input, and skip the inspector for the rest of the read.
        try:
            from hearth.engine.pdf.font_encodings import FontEncodings  # noqa: PLC0415

            if self._gap:
                return FontEncodings(self._alone(number)).recover(0, frame, glyphs)
            if self._encodings is None:
                self._encodings = FontEncodings(self._body)
            return self._encodings.recover(number, frame, glyphs)
        except Exception as exc:
            self._font_inspection_failed = True
            self._encodings = None
            logger.warning(
                "PDF font inspection disabled on page %d (%.80s); using PDFium glyphs",
                number + 1,
                type(exc).__name__,
            )
            return glyphs

    def _alone(self, number: int) -> bytes:
        """A file of this page only. pypdf reads the whole page tree first, also what is missing."""
        copy, out = pdfium.PdfDocument.new(), BytesIO()
        try:
            copy.import_pages(self._document, [number])
            copy.save(out)
            return out.getvalue()
        finally:
            copy.close()

    def page(self, number: int) -> PageContent:
        page = self._document[number]
        try:
            frame = _frame(page)
            textpage = page.get_textpage()
            try:
                glyphs = page_glyphs(page.raw, textpage.raw, frame, self._styles)
            finally:
                textpage.close()
            glyphs = self._recover_glyphs(number, frame, glyphs)
            blocks = text_blocks(compose_accents(glyphs), self._styles.styles)
            shapes = page_shapes(page.raw, frame) if blocks else ()
            links = _links(page.raw, self._document.raw)
            scanned = _scanned(page.raw, frame, blocks)
            return PageContent(frame.width, blocks, shapes, links, scanned, frame.height)
        finally:
            page.close()

    def image(self, number: int, long_side: int) -> "Image":
        """The page as displayed, in colour, for a reader that looks at it."""
        page = self._document[number]
        try:
            bitmap = page.render(scale=long_side / max(1.0, *page.get_size()))
            try:
                # A copy: the picture must not point into the bitmap's memory once it is closed.
                image: Image = bitmap.to_pil().convert("RGB").copy()
                return image
            finally:
                bitmap.close()
        finally:
            page.close()

    def raster(self, number: int, dpi: float) -> Raster:
        """The page as displayed, in grey, for text recognition."""
        page = self._document[number]
        try:
            return _raster(page, dpi)
        finally:
            page.close()


def _raster(page: Any, dpi: float) -> Raster:
    width, height = page.get_size()
    scale = min(dpi / 72, (_MAX_PIXELS / max(1.0, width * height)) ** 0.5)
    bitmap = page.render(scale=scale, grayscale=True)
    try:
        return Raster(bytes(bitmap.buffer), bitmap.width, bitmap.height, bitmap.stride, scale)
    finally:
        bitmap.close()


def sample_raster(text: str, dpi: float) -> Raster:
    """Lines of Helvetica rendered to grey pixels: a known input for checking OCR."""
    lines = text.split("\n")
    height = 60 + 28 * (len(lines) - 1)
    document = pdfium.PdfDocument.new()
    try:
        page = document.new_page(24 + max(map(len, lines)) * 12, height)
        for number, line in enumerate(lines):
            if line:
                _write_line(document, page, line, height - 38 - 28 * number)
        page.gen_content()
        try:
            return _raster(page, dpi)
        finally:
            page.close()
    finally:
        document.close()


def _write_line(document: pdfium.PdfDocument, page: pdfium.PdfPage, line: str, y: float) -> None:
    handle = pdfium_c.FPDFPageObj_NewTextObj(document.raw, b"Helvetica", ctypes.c_float(20))
    encoded = ctypes.create_string_buffer((line + "\0").encode("utf-16-le"))
    pdfium_c.FPDFText_SetText(handle, ctypes.cast(encoded, ctypes.POINTER(pdfium_c.FPDF_WCHAR)))
    pdfium_c.FPDFPageObj_Transform(handle, 1, 0, 0, 1, 12, y)
    pdfium_c.FPDFPage_InsertObject(page.raw, handle)


def _precheck(body: bytes) -> Rejected | None:
    if b"%PDF-" not in body[:_HEAD]:
        return Rejected("invalid_pdf", "Invalid PDF: no %PDF- header")
    if b"%%EOF" not in body[-_TAIL:] and not _TRAILER_END.search(body[-_TAIL:]):
        # PDFium rebuilds a damaged cross-reference table, but a file cut short loses whatever
        # followed the cut, so a truncated download is refused rather than read in part.
        return Rejected("invalid_pdf", "Invalid PDF: file is truncated (no %%EOF end marker)")
    return None


@contextmanager
def opened(body: bytes, missing: tuple[int, int] | None = None) -> Iterator[PdfSource | Rejected]:
    """The open document, or why it cannot be read; `missing` as in RawResource."""
    if rejected := _precheck(body):
        yield rejected
        return
    gap = FileWithGap(body, missing) if missing else None
    try:
        document = pdfium.PdfDocument(gap or body)
    except pdfium.PdfiumError as exc:
        code = getattr(exc, "err_code", None)
        if code == pdfium_c.FPDF_ERR_PASSWORD:
            yield Rejected("pdf_encrypted", "PDF requires a password")
        elif code == pdfium_c.FPDF_ERR_SECURITY:
            yield Rejected("pdf_encrypted", "PDF uses an unsupported encryption scheme")
        else:
            yield Rejected("invalid_pdf", f"Invalid PDF: {exc}")
        return
    try:
        if gap and gap.missed:  # PDFium would have rebuilt the table of objects from a part.
            yield Rejected("invalid_pdf", "The part that arrived does not open")
        else:
            yield PdfSource(document, body, gap)
    finally:
        document.close()
