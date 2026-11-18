"""Turn fixture PDFs into scans: each chosen page is rendered to a grey image and replaced
by a page that holds only that image, the way a scanner would deliver it."""

import ctypes
import io
from collections.abc import Collection

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c


def _image_page(
    out: pdfium.PdfDocument, page: pdfium.PdfPage, index: int, dpi: float, angle: float
) -> pdfium.PdfPage:
    width, height = page.get_size()
    bitmap = page.render(scale=dpi / 72, grayscale=True)
    target = out.new_page(width, height, index=index)
    image = pdfium.PdfImage.new(out)
    image.set_bitmap(bitmap)
    # The image fills the unit square; scale it to the page and turn it about the centre.
    matrix = pdfium.PdfMatrix().scale(width, height).translate(-width / 2, -height / 2)
    matrix = matrix.rotate(angle).translate(width / 2, height / 2)
    image.set_matrix(matrix)
    target.insert_obj(image)
    target.gen_content()
    return target


def _stamp(out: pdfium.PdfDocument, page: pdfium.PdfPage, text: str) -> None:
    """A line of real text over the scan, as court filing systems stamp a header."""
    handle = pdfium_c.FPDFPageObj_NewTextObj(out.raw, b"Helvetica", ctypes.c_float(8))
    encoded = ctypes.create_string_buffer((text + "\0").encode("utf-16-le"))
    pdfium_c.FPDFText_SetText(handle, ctypes.cast(encoded, ctypes.POINTER(pdfium_c.FPDF_WCHAR)))
    pdfium_c.FPDFPageObj_Transform(handle, 1, 0, 0, 1, 36, page.get_size()[1] - 20)
    pdfium_c.FPDFPage_InsertObject(page.raw, handle)
    page.gen_content()


def scanned(
    pdf: bytes,
    *,
    pages: Collection[int] | None = None,
    dpi: float = 150,
    angle: float = 0.0,
    stamp: str | None = None,
) -> bytes:
    """The PDF with the given 0-based pages (all by default) replaced by scans of them."""
    source = pdfium.PdfDocument(pdf)
    out = pdfium.PdfDocument.new()
    for index in range(len(source)):
        if pages is not None and index not in pages:
            out.import_pages(source, [index], index=index)
            continue
        target = _image_page(out, source[index], index, dpi, angle)
        if stamp:
            _stamp(out, target, stamp)
    buffer = io.BytesIO()
    out.save(buffer)
    return buffer.getvalue()
