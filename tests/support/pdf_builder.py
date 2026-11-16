"""Build small fixture PDFs with reportlab, placing text the way a page is read: top-left
coordinates, with y at the text baseline."""

from dataclasses import dataclass, field
from io import BytesIO
from typing import Any

from reportlab.lib import pdfencrypt
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas

A4 = (595.0, 842.0)
FONTS = {
    "helv": "Helvetica",
    "hebo": "Helvetica-Bold",
    "cour": "Courier",
    "tiro": "Times-Roman",
    "china-s": "STSong-Light",
}


@dataclass
class _Page:
    width: float
    height: float
    ops: list[tuple[str, tuple[Any, ...]]] = field(default_factory=list)


@dataclass
class PdfBuilder:
    """Pages of positioned text, rules, links and bookmarks, rendered on `build()`."""

    pages: list[_Page] = field(default_factory=list)
    marks: list[tuple[int, str, int, float | None]] = field(default_factory=list)

    def page(self, width: float = A4[0], height: float = A4[1]) -> "PdfBuilder":
        self.pages.append(_Page(width, height))
        return self

    def text(
        self, x: float, y: float, text: str, *, size: float = 11, font: str = "helv"
    ) -> "PdfBuilder":
        """Lines of text from a baseline at (x, y); each newline moves down 1.2 sizes."""
        self.pages[-1].ops.append(("text", (x, y, text, size, FONTS.get(font, font))))
        return self

    def line(self, x0: float, y0: float, x1: float, y1: float) -> "PdfBuilder":
        self.pages[-1].ops.append(("line", (x0, y0, x1, y1)))
        return self

    def fill(self, x0: float, y0: float, x1: float, y1: float) -> "PdfBuilder":
        """A filled rectangle with no outline, the way thin table rules are often painted."""
        self.pages[-1].ops.append(("fill", (x0, y0, x1, y1)))
        return self

    def link(self, x0: float, y0: float, x1: float, y1: float, url: str) -> "PdfBuilder":
        self.pages[-1].ops.append(("link", (x0, y0, x1, y1, url)))
        return self

    def bookmark(self, level: int, title: str, page: int, y: float | None) -> "PdfBuilder":
        """An outline entry (level 1 at the top) pointing at a 1-based page and top-left y;
        without a y it fits the whole page."""
        self.marks.append((level, title, page, y))
        return self

    def build(self, *, password: str | None = None) -> bytes:
        buffer = BytesIO()
        encrypt = (
            pdfencrypt.StandardEncryption(password, ownerPassword=password + "-owner")
            if password
            else None
        )
        pdf = canvas.Canvas(buffer, pagesize=A4, encrypt=encrypt, pageCompression=0)
        marks = sorted(enumerate(self.marks), key=lambda item: (item[1][2], item[0]))
        for number, page in enumerate(self.pages, 1):
            pdf.setPageSize((page.width, page.height))
            for kind, args in page.ops:
                _draw(pdf, page, kind, args)
            for index, (level, title, target, y) in marks:
                if target == number:
                    key = f"mark{index}"
                    if y is None:
                        pdf.bookmarkPage(key, fit="Fit")
                    else:
                        pdf.bookmarkPage(key, fit="XYZ", left=0, top=page.height - y)
                    pdf.addOutlineEntry(title, key, level=level - 1)
            pdf.showPage()
        pdf.save()
        return buffer.getvalue()


def _draw(pdf: canvas.Canvas, page: _Page, kind: str, args: tuple[Any, ...]) -> None:
    height = page.height
    if kind == "text":
        x, y, text, size, font = args
        if font == "STSong-Light" and font not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(UnicodeCIDFont(font))
        pdf.setFont(font, size)
        for row, line in enumerate(text.split("\n")):
            pdf.drawString(x, height - y - row * size * 1.2, line)
    elif kind == "line":
        x0, y0, x1, y1 = args
        pdf.line(x0, height - y0, x1, height - y1)
    elif kind == "fill":
        x0, y0, x1, y1 = args
        pdf.setFillGray(0.87)
        pdf.rect(x0, height - y1, x1 - x0, y1 - y0, stroke=0, fill=1)
        pdf.setFillGray(0)
    elif kind == "link":
        x0, y0, x1, y1, url = args
        pdf.linkURL(url, (x0, height - y1, x1, height - y0), relative=0)
