"""PDF reading order using text blocks, column bands and font evidence."""

import hashlib
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from pypdfium2 import PdfiumError

from hearth.config import paths
from hearth.engine.content import content_units
from hearth.engine.direct import RawResource
from hearth.engine.documents import stats
from hearth.engine.markdown import fence
from hearth.engine.pdf_outline import Bookmark, Heading, Item, apply_bookmarks, bookmarks_by_page
from hearth.engine.pdf_source import PageContent, PdfSource, Rejected, opened
from hearth.engine.pdf_structure import (
    TextBlock as _TextBlock,
)
from hearth.engine.pdf_structure import (
    body_size as _body_size,
)
from hearth.engine.pdf_structure import (
    combine_table_blocks,
    numbered_heading,
    split_headings,
    structured_text,
)
from hearth.engine.pdf_tables import RuledTable, place_tables, ruled_tables
from hearth.models import BlockInfo, Diagnostics, Document

PDF_PAGE_CAP = 500
PDF_TIMEOUT_S = 15.0
_ROW = 0.25  # Body sizes within which block tops count as one row.
_SECTION_NUMBER = re.compile(r"\d+(?:\.\d+)+\.?\s+[^\W\d_]")


def _heading(block: _TextBlock, body: float) -> int:
    # Only short text substantially larger than the body font is a heading.
    text = block.text
    if numbered_heading(block, body):
        return 2
    prose = re.search(r"[^\W\d_]{3,}", text) and not re.search(r"[=∑∫≤≥]", text)
    if not block.code and prose and len(text.split()) <= 25 and block.size >= body * 1.3:
        return 1 if block.size >= body * 1.7 else 2
    return 0


def _top_down(blocks: list[_TextBlock], body: float) -> list[_TextBlock]:
    """Blocks top to bottom; blocks whose tops share a row read left to right."""
    rows: list[list[_TextBlock]] = []
    for block in sorted(blocks, key=lambda b: (b.bbox[1], b.bbox[0])):
        # Fonts differ in ascent, so a bullet's top can sit below its item's (RFC 9110 13.2.2).
        if rows and block.bbox[1] - rows[-1][0].bbox[1] < body * _ROW:
            rows[-1].append(block)
        else:
            rows.append([block])
    return [block for row in rows for block in sorted(row, key=lambda b: b.bbox[0])]


def _ordered(blocks: tuple[_TextBlock, ...], width: float, body: float) -> tuple[_TextBlock, ...]:
    # Split reading bands at full-width text/headings, then read each column top to bottom.
    middle = width / 2
    right = [b for b in blocks if b.bbox[0] >= middle * 0.95]
    left = [b for b in blocks if b.bbox[2] < middle * 1.05 and not _heading(b, body)]
    if not right or not left:
        return tuple(_top_down(list(blocks), body))
    dividers = sorted(
        (b for b in blocks if b.bbox[0] < middle < b.bbox[2]),
        key=lambda b: b.bbox[1],
    )
    remaining = [b for b in blocks if b not in dividers]
    result: list[_TextBlock] = []
    for divider in [*dividers, None]:
        band = [b for b in remaining if divider is None or b.bbox[1] < divider.bbox[1]]
        result.extend(_top_down([b for b in band if b.bbox[0] < middle * 0.95], body))
        result.extend(_top_down([b for b in band if b.bbox[0] >= middle * 0.95], body))
        remaining = [b for b in remaining if b not in band]
        if divider:
            result.append(divider)
    return tuple(result)


def _page_items(page: PageContent, marks: tuple[Bookmark, ...]) -> tuple[tuple[Item, ...], float]:
    body = _body_size(page.blocks)
    blocks = tuple(part for block in page.blocks for part in split_headings(block, body))
    tables, blocks = ruled_tables(page.shapes, blocks, body)
    ordered = combine_table_blocks(_ordered(blocks, page.width, body), body)
    return apply_bookmarks(place_tables(ordered, tables), marks), body


def _nested(level: int, text: str, floor: int) -> int:
    """The level of a detected heading once bookmarked headings have started (floor > 0)."""
    if not level or not floor:
        return level
    # Bookmarks own the outline; unbookmarked "Chapter 2" labels and captions would split
    # sections (pdf-cam-techreport), so only numbered sections the tree omits stay, nested.
    return min(6, max(level, floor + 1)) if _SECTION_NUMBER.match(text) else 0


def _page_markdown(
    page: PageContent, marks: tuple[Bookmark, ...], floor: int
) -> tuple[str, int, int]:
    """Page Markdown, its word count, and the level of the last bookmarked heading so far."""
    items, body = _page_items(page, marks)
    result = []
    words = 0
    for item in items:
        if isinstance(item, Heading):
            floor = item.level
            text = "#" * item.level + " " + item.text
        elif isinstance(item, RuledTable):
            text = item.markdown()
        elif item.code:
            text = fence(item.text)
        else:
            text = structured_text(item, body)
            level = _nested(_heading(item, body), text, floor)
            if text and level:
                text = "#" * level + " " + text
        if text:
            words += content_units(text)
            result.append(text)
    return "\n\n".join(result), words, floor


def _pages_markdown(pdf: PdfSource) -> tuple[tuple[str, ...], int, tuple[str, ...]]:
    """Each page's Markdown, the word count, and the document's web links in page order."""
    marks = bookmarks_by_page(pdf.outline(), pdf.page_count)
    pages: list[str] = []
    links: list[str] = []
    words = 0
    floor = 0
    for number in range(pdf.page_count):
        page = pdf.page(number)
        markdown, count, floor = _page_markdown(page, marks.get(number, ()), floor)
        pages.append(markdown)
        links.extend(page.links)
        words += count
    return tuple(pages), words, tuple(dict.fromkeys(links))


def save_bytes(raw: RawResource, suffix: str) -> Path:
    root = paths().out_dir
    root.mkdir(parents=True, exist_ok=True)
    path = root / (hashlib.sha256(raw.body).hexdigest()[:24] + suffix)
    path.write_bytes(raw.body)
    return path


def _base(raw: RawResource) -> Document:
    return Document(
        url=raw.url,
        final_url=raw.final_url,
        status="ok",
        http_status=raw.status,
        content_type="pdf",
        tier="direct",
        fetched_at=raw.fetched_at,
    )


def _parse_pdf(raw: RawResource) -> Document:
    base = _base(raw)
    try:
        with opened(raw.body) as pdf:
            if isinstance(pdf, Rejected):
                if pdf.kind == "pdf_encrypted":
                    return _unsupported(base, raw, pdf.kind, pdf.reason)
                return _failure(base, pdf.kind, pdf.reason)
            if pdf.page_count > PDF_PAGE_CAP:
                return _unsupported(
                    base, raw, "pdf_page_limit", f"PDF exceeds {PDF_PAGE_CAP} page limit"
                )
            pages, words, links = _pages_markdown(pdf)
            title = pdf.title
    except PdfiumError as exc:
        # A document that opens can still hold pages PDFium cannot load.
        return _failure(base, "invalid_pdf", f"Invalid PDF: {exc}")
    if not any(pages):
        return _unsupported(base, raw, "pdf_no_text_layer", "PDF has no extractable text layer")
    markdown = "\n\n".join(f"<!-- page {i} -->\n\n{text}" for i, text in enumerate(pages, 1))
    warnings: tuple[str, ...] = ("pdf_pages_without_text",) if not all(pages) else ()
    # Count extracted page text, excluding our synthetic page-number comments.
    if words < 50:
        warnings += ("thin_content",)
    return base.model_copy(
        update={
            "title": title,
            "markdown": markdown,
            "links": links,
            "stats": stats(markdown, links).model_copy(
                update={"pages": len(pages), "words": words}
            ),
            "diagnostics": Diagnostics(warnings=warnings),
        }
    )


def _unsupported(base: Document, raw: RawResource, kind: str, evidence: str) -> Document:
    return base.model_copy(
        update={
            "status": "unsupported",
            "saved_path": str(save_bytes(raw, ".pdf")),
            "block": BlockInfo(
                kind=kind,
                evidence=evidence,
                suggestion="Read the saved file with a PDF-capable tool.",
            ),
        }
    )


def _failure(base: Document, kind: str, reason: str) -> Document:
    reason = " ".join(reason.split())[:2000]
    return base.model_copy(
        update={
            "status": "error",
            "error": reason,
            "block": BlockInfo(kind=kind, evidence=reason, suggestion="Check the PDF source file."),
        }
    )


def read_pdf(raw: RawResource, *, deadline: float | None = None) -> Document:
    """Isolate native PDF work so the scrape deadline can terminate it, not abandon a thread."""
    deadline = min(deadline or float("inf"), time.monotonic() + PDF_TIMEOUT_S)
    root = paths().home / "run" / "pdf"
    root.mkdir(parents=True, exist_ok=True)
    base = _base(raw)
    with tempfile.TemporaryDirectory(dir=root) as temporary:
        directory = Path(temporary)
        raw.save(directory / "input")
        remaining = deadline - time.monotonic() - 0.05
        if remaining <= 0:
            return _failure(base, "timeout", "PDF parsing timed out")
        with subprocess.Popen(  # noqa: S603 - fixed interpreter/module, generated local path
            [sys.executable, "-m", "hearth.engine.pdf", str(directory)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ) as process:
            try:
                process.wait(timeout=max(0, deadline - time.monotonic() - 0.05))
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
                return _failure(base, "timeout", "PDF parsing timed out")
            output = directory / "document.json"
            if process.returncode or not output.is_file():
                return _failure(base, "invalid_pdf", "PDF parser exited without a result")
            return Document.model_validate_json(output.read_bytes())


def _worker(directory: Path) -> None:
    document = _parse_pdf(RawResource.load(directory / "input"))
    (directory / "document.json").write_text(document.model_dump_json())


if __name__ == "__main__":
    _worker(Path(sys.argv[1]))
