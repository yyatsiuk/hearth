"""All PDFium access: open a PDF and read pages as library-neutral, top-left positioned data.

PDFium is not thread-safe; callers run this inside the dedicated parser subprocess.
"""

import ctypes
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

from hearth.engine.pdf_frame import Frame
from hearth.engine.pdf_glyphs import Styles, page_glyphs
from hearth.engine.pdf_layout import text_blocks
from hearth.engine.pdf_outline import OutlineEntry
from hearth.engine.pdf_shapes import Shape, page_shapes
from hearth.engine.pdf_structure import TextBlock

_HEAD = 1024  # The header may follow up to 1 KiB of junk, as readers allow.
_TAIL = 2048  # A complete file ends with %%EOF; readers look for it near the end.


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

    def __init__(self, document: Any) -> None:
        self._document = document
        self._styles = Styles()
        self.page_count = len(document)

    @property
    def title(self) -> str | None:
        return str(self._document.get_metadata_value("Title")).strip() or None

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

    def _frame(self, number: int) -> Frame:
        page = self._document[number]
        try:
            return _frame(page)
        finally:
            page.close()

    def page(self, number: int) -> PageContent:
        page = self._document[number]
        try:
            frame = _frame(page)
            textpage = page.get_textpage()
            try:
                glyphs = page_glyphs(page.raw, textpage.raw, frame, self._styles)
            finally:
                textpage.close()
            blocks = text_blocks(glyphs, self._styles.styles)
            shapes = page_shapes(page.raw, frame) if blocks else ()
            return PageContent(frame.width, blocks, shapes, _links(page.raw, self._document.raw))
        finally:
            page.close()


def _precheck(body: bytes) -> Rejected | None:
    if b"%PDF-" not in body[:_HEAD]:
        return Rejected("invalid_pdf", "Invalid PDF: no %PDF- header")
    if b"%%EOF" not in body[-_TAIL:]:
        # PDFium rebuilds a damaged cross-reference table, but a file cut short loses whatever
        # followed the cut, so a truncated download is refused rather than read in part.
        return Rejected("invalid_pdf", "Invalid PDF: file is truncated (no %%EOF end marker)")
    return None


@contextmanager
def opened(body: bytes) -> Iterator[PdfSource | Rejected]:
    """The open document, or why it cannot be read."""
    if rejected := _precheck(body):
        yield rejected
        return
    try:
        document = pdfium.PdfDocument(body)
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
        yield PdfSource(document)
    finally:
        document.close()
