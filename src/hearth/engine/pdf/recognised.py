"""One scanned page recognised, and the pages of a file kept from earlier reads."""

import time
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

from hearth.cache import ocr_pages
from hearth.engine.pdf import ocr as pdf_ocr
from hearth.engine.pdf.ocr_layout import OcrLine
from hearth.engine.pdf.source import PdfSource

# A recognised page: its displayed width and height in points, and its lines.
Recognised = tuple[float, float, tuple[OcrLine, ...]]


def recognise_page(
    pdf: PdfSource, number: int, stop_at: float, *, strict: bool = False
) -> Recognised | None:
    """The page's lines, or None when the time ran out. `strict` as in `ocr.recognise`."""
    raster = pdf.raster(number, pdf_ocr.OCR_DPI)
    recognise = partial(pdf_ocr.recognise, strict=True) if strict else pdf_ocr.recognise
    lines = recognise(raster, stop_at - time.monotonic())
    return (
        None
        if lines is None
        else (raster.width / raster.scale, raster.height / raster.scale, lines)
    )


def packed(page: Recognised) -> list[object]:
    """The page as JSON holds it."""
    width, height, lines = page
    return [width, height, [(line.text, line.bbox, line.confidence) for line in lines]]


def unpacked(data: Any) -> Recognised | None:
    """The page `packed` wrote; None for anything else."""
    try:
        width, height, lines = data
        return (
            float(width),
            float(height),
            tuple(OcrLine(str(text), tuple(box), float(sure)) for text, box, sure in lines),
        )
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True, slots=True)
class KeptPages:
    """This file's recognised pages from earlier reads; takes new ones. No folder keeps nothing."""

    directory: Path | None = None

    def load(self, number: int) -> Recognised | None:
        if self.directory is None:
            return None
        return unpacked(ocr_pages.load(self.directory, self._name(number)))

    def save(self, number: int, page: Recognised) -> None:
        if self.directory and page[2]:
            ocr_pages.save(self.directory, self._name(number), packed(page))

    @staticmethod
    def _name(number: int) -> str:
        return f"{number}-{pdf_ocr.OCR_DPI}"
