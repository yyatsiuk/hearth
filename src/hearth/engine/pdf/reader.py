"""PDF reading order using text blocks, column bands and font evidence."""

import hashlib
import logging
import re
import select
import signal
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from pypdfium2 import PdfiumError

from hearth.config import paths
from hearth.config.child import child_context
from hearth.config.private_files import private_directory, private_file_opener
from hearth.engine.content import content_units
from hearth.engine.extract.doc_stats import stats
from hearth.engine.pdf import ocr as pdf_ocr
from hearth.engine.pdf.columns import ordered as _ordered
from hearth.engine.pdf.heading_series import HeadingSeries, cover_year_line, join_display_lines
from hearth.engine.pdf.ocr_layout import ocr_blocks
from hearth.engine.pdf.outline import Bookmark, Heading, Item, apply_bookmarks, bookmarks_by_page
from hearth.engine.pdf.source import PageContent, PdfSource, Rejected, opened
from hearth.engine.pdf.structure import TextBlock as _TextBlock
from hearth.engine.pdf.structure import body_size as _body_size
from hearth.engine.pdf.structure import (
    combine_table_blocks,
    heading_level,
    split_headings,
    structured_text,
)
from hearth.engine.pdf.table_continuation import PageTables, join_continuations, page_edges
from hearth.engine.pdf.table_text import PdfTable
from hearth.engine.pdf.tables import page_tables
from hearth.models import BlockInfo, Diagnostics, Document
from hearth.raw_resource import RawResource
from hearth.reading.focus import PDF_SEARCH

# Pages read per request. CPU time to page 300 was 4.7-8.9 s on 9 of 10 long PDFs measured
# on 2026-11-17, within the parse budget below; page 500 took up to 13.5 s (DESIGN.md 5).
# A read with a query has no page cap: it searches every page the time limit allows (a
# 480-page programme parsed whole in 4.5 s; its answer was on pages 305-312, 2026-11-30).
PDF_PAGE_CAP = 300
PDF_TIMEOUT_S = 15.0
_STOP_MARGIN_S = 0.5  # Parse time kept back to assemble and write a document stopped early.
logger = logging.getLogger(__name__)
_SECTION_NUMBER = re.compile(r"\d+(?:\.\d+)+\.?\s+[^\W\d_]")


def _page_items(page: PageContent, marks: tuple[Bookmark, ...]) -> tuple[tuple[Item, ...], float]:
    body = _body_size(page.blocks)
    blocks = tuple(part for block in page.blocks for part in split_headings(block, body))
    tables, blocks = page_tables(page.shapes, blocks, body)
    # Order a table's rectangle along with the text, so its caption stays in its page column.
    positions = {t.bbox: t for t in tables}
    markers = (_TextBlock(bbox=box) for box in positions)
    ordered = combine_table_blocks(_ordered((*blocks, *markers), page.width, body), body)
    items = tuple(positions[b.bbox] if not b.lines and b.bbox in positions else b for b in ordered)
    return apply_bookmarks(items, marks), body


def _nested(level: int, text: str, floor: int) -> int:
    """The level of a detected heading once bookmarked headings have started (floor > 0)."""
    if not level or not floor:
        return level
    # Bookmarks own the outline; unbookmarked "Chapter 2" labels and captions would split
    # sections (pdf-cam-techreport), so only numbered sections the tree omits stay, nested.
    return min(6, max(level, floor + 1)) if _SECTION_NUMBER.match(text) else 0


def _page_markdown(
    page: PageContent,
    marks: tuple[Bookmark, ...],
    floor: int,
    *,
    series: HeadingSeries,
    page_index: int,
    cover: bool,
    title: str,
) -> tuple[str, int, int, PageTables | None]:
    """Page Markdown, its word count, and the level of the last bookmarked heading so far."""
    items, body = _page_items(page, marks)
    result = []
    words = 0
    offset = 0
    displayed = join_display_lines(items, body, title)
    for index, item in enumerate(displayed):
        level = 0
        if isinstance(item, Heading):
            floor = level = item.level
            text = "#" * item.level + " " + item.text
        elif isinstance(item, PdfTable):
            text = item.markdown()
        elif item.code:
            from hearth.engine.extract.markdown import fence  # noqa: PLC0415 - only code needs the HTML emitter

            text = fence(item.text)
        else:
            text = structured_text(item, body)
            level = _nested(heading_level(item, body), text, floor)
            if level and cover and index == 1 and cover_year_line(displayed[0], item, body):
                level = 0
            if text and level:
                text = "#" * level + " " + text
        if text:
            following = displayed[index + 1] if index + 1 < len(displayed) else None
            series.observe(page_index, offset, item, text, body, level, following)
            offset += len(text) + 2
            words += content_units(text)
            result.append(text)
    return "\n\n".join(result), words, floor, page_edges(items, page.height)


def _floor_before(marks: dict[int, tuple[Bookmark, ...]], first: int) -> int:
    """The level of the last bookmark before the first page read, as if it had been read."""
    earlier = [page for page in marks if page < first]
    return marks[max(earlier)][-1].level if earlier else 0


@dataclass(frozen=True, slots=True)
class _Read:
    pages: tuple[str, ...]  # Markdown of each page read, from the window's first page on.
    words: int
    links: tuple[str, ...]  # Web links in page order.
    ocr: tuple[int, ...] = ()  # Page numbers (0-based) whose text came from OCR.
    ocr_late: int | None = None  # A page whose OCR did not finish before the time limit.
    wanted_ocr: bool = False  # A page had no usable text layer.


def _recognised(
    pdf: PdfSource, number: int, page: PageContent, stop_at: float
) -> PageContent | None:
    """The page read by OCR, the page as it was when OCR found nothing, or None out of time."""
    raster = pdf.raster(number, pdf_ocr.OCR_DPI)
    lines = pdf_ocr.recognise(raster, stop_at - time.monotonic())
    if lines is None:
        pdf_ocr.start_warm_up()
        return None
    blocks = ocr_blocks(lines)
    return (
        PageContent(
            raster.width / raster.scale, blocks, (), page.links, height=raster.height / raster.scale
        )
        if blocks
        else page
    )


def _pages_markdown(pdf: PdfSource, window: range, stop_at: float) -> _Read:
    """Pages of the window in order, stopping early when the next page might miss stop_at."""
    # Bookmarks are placed by position only on the first PDF_PAGE_CAP pages, as in a window:
    # locating them costs a page load each (pdf_source.outline). Later pages of a search
    # match bookmark titles without a position.
    located = range(window.start, min(window.stop, window.start + PDF_PAGE_CAP))
    marks = bookmarks_by_page(pdf.outline(located), pdf.page_count)
    pages: list[str] = []
    table_edges: list[PageTables | None] = []
    links: list[str] = []
    ocr: list[int] = []
    words = 0
    series = HeadingSeries(bookmarked=bool(marks))
    title = " ".join((pdf.title or "").casefold().split())
    floor = _floor_before(marks, window.start)
    slowest = 0.0
    wanted = False
    late: int | None = None
    for number in window:
        # Twice the slowest page so far: one dense page can take seconds (pdf-cases tokio).
        if pages and time.monotonic() + 2 * slowest > stop_at:
            break
        started = time.monotonic()
        page = pdf.page(number)
        if not page.blocks or page.scanned:
            wanted = True
            if pdf_ocr.unavailable() is None:
                # OCR has its own clock. Its one-time engine load cannot predict the next page.
                ocr_start = time.monotonic()
                recognised = _recognised(pdf, number, page, stop_at)
                started += time.monotonic() - ocr_start
                if recognised is None:
                    late = number
                    break
                if recognised is not page:
                    ocr.append(number)
                page = recognised
        markdown, count, floor, edges = _page_markdown(
            page,
            marks.get(number, ()),
            floor,
            series=series,
            page_index=len(pages),
            cover=number == 0,
            title=title,
        )
        table_edges.append(edges)
        pages.append(markdown)
        links.extend(page.links)
        words += count
        slowest = max(slowest, time.monotonic() - started)
    pages = series.apply(pages)
    return _Read(
        tuple(join_continuations(pages, table_edges, window.start + 1)),
        words,
        tuple(dict.fromkeys(links)),
        ocr=tuple(ocr),
        ocr_late=late,
        wanted_ocr=wanted,
    )


def save_bytes(raw: RawResource, suffix: str) -> Path:
    root = paths().out_dir
    private_directory(root)
    path = root / (hashlib.sha256(raw.body).hexdigest()[:24] + suffix)
    with open(path, "wb", opener=private_file_opener) as output:
        output.write(raw.body)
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


def _parse_pdf(
    raw: RawResource,
    first_page: int = 1,
    budget_s: float = PDF_TIMEOUT_S,
    *,
    searching: bool = False,
) -> Document:
    """The window from `first_page`; with `searching`, every page to the end in the time."""
    stop_at = time.monotonic() + budget_s - _STOP_MARGIN_S
    base = _base(raw)
    try:
        with opened(raw.body) as pdf:
            if isinstance(pdf, Rejected):
                if pdf.kind == "pdf_encrypted":
                    return _unsupported(base, raw, pdf.kind, pdf.reason)
                return _failure(base, pdf.kind, pdf.reason)
            total = pdf.page_count
            if first_page > total:
                reason = f"first_page {first_page} is past the end; the PDF has {total} pages"
                return _failure(base, "pdf_page_range", reason)
            last_page = total if searching else min(total, first_page - 1 + PDF_PAGE_CAP)
            window = range(first_page - 1, last_page)
            read = _pages_markdown(pdf, window, stop_at)
            title = pdf.title
    except PdfiumError as exc:
        # A document that opens can still hold pages PDFium cannot load.
        return _failure(base, "invalid_pdf", f"Invalid PDF: {exc}")
    last = window.start + len(read.pages)
    partial = window.start > 0 or last < total
    if not any(read.pages):
        return _without_text(base, raw, read, f"{first_page}-{last}" if partial else "")
    ocr = set(read.ocr)
    markdown = "\n\n".join(
        f"<!-- page {number}{' (OCR)' if number - 1 in ocr else ''} -->\n\n{text}"
        for number, text in enumerate(read.pages, window.start + 1)
    )
    warnings: tuple[str, ...] = ("pdf_pages_without_text",) if not all(read.pages) else ()
    if ocr:
        warnings += ("pdf_ocr",)
    if partial:
        warnings += ("pdf_partial",)
    if last < window.stop:
        warnings += ("pdf_time_limit",)
    # Count extracted page text, excluding our synthetic page-number comments.
    if read.words < 50:
        warnings += ("thin_content",)
    meta = (
        {"pdf_pages": str(total), "pdf_first_page": str(first_page), "pdf_last_page": str(last)}
        if partial
        else {}
    )
    if searching and (last < window.stop or len(read.pages) > PDF_PAGE_CAP):
        # Only a search that stopped early or went beyond an ordinary window needs its own key.
        meta = {**meta, PDF_SEARCH: "true"}
    if ocr or read.ocr_late is not None:
        meta = {**meta, "pdf_ocr_pages": str(len(ocr))}
    return base.model_copy(
        update={
            "title": title,
            "markdown": markdown,
            "links": read.links,
            "meta": meta,
            "stats": stats(markdown, read.links).model_copy(
                update={"pages": len(read.pages), "words": read.words}
            ),
            "diagnostics": Diagnostics(warnings=warnings),
        }
    )


def _without_text(base: Document, raw: RawResource, read: _Read, pages: str) -> Document:
    """No page read gave text: say whether OCR was missing, found nothing or ran out of time."""
    if read.ocr_late is not None:
        page = read.ocr_late + 1
        reason = f"Text recognition (OCR) of page {page} did not finish before the time limit. "
        reason += "OCR returned text for 0 pages."
        doc = _failure(
            base,
            "timeout",
            reason,
            suggestion=f"Retry from page {page} with a longer time limit or read the saved PDF.",
        )
        return doc.model_copy(update={"saved_path": str(save_bytes(raw, ".pdf"))})
    evidence = f"Pages {pages} of the PDF have" if pages else "PDF has"
    evidence += " no extractable text layer"
    if read.wanted_ocr:
        missing = pdf_ocr.unavailable()
        evidence += f"; OCR is unavailable: {missing}" if missing else "; OCR found no text"
    return _unsupported(base, raw, "pdf_no_text_layer", evidence)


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


def _failure(
    base: Document, kind: str, reason: str, *, suggestion: str = "Check the PDF source file."
) -> Document:
    reason = " ".join(reason.split())[:2000]
    return base.model_copy(
        update={
            "status": "error",
            "error": reason,
            "block": BlockInfo(kind=kind, evidence=reason, suggestion=suggestion),
        }
    )


def _exit_reason(returncode: int, stderr: Path) -> tuple[str, str]:
    """The block kind and one line on why the parser process ended without a document."""
    if returncode < 0:
        try:
            name = signal.Signals(-returncode).name
        except ValueError:
            name = f"signal {-returncode}"
        reason = f"PDF parser was killed by {name}"
        if -returncode == signal.SIGKILL:
            reason += " (the system may be short of memory)"
        return "parser_killed", reason
    lines = stderr.read_text(errors="replace").strip().splitlines() if stderr.is_file() else []
    # The last line of a traceback names the exception and its message.
    last = lines[-1].strip() if lines else f"exit status {returncode}"
    return "invalid_pdf", f"PDF parser failed: {last}"


def _wait_for_parser(process: subprocess.Popen[bytes], deadline: float) -> None:
    # On macOS, Popen.wait(timeout) sleeps up to 50 ms between exit checks.
    # Observe exit without reaping; Popen still owns the PID and its return code.
    if sys.platform == "darwin":
        try:
            with closing(select.kqueue()) as queue:
                event = select.kevent(
                    process.pid,
                    filter=select.KQ_FILTER_PROC,
                    flags=select.KQ_EV_ADD,
                    fflags=select.KQ_NOTE_EXIT,
                )
                queue.control([event], 1, max(0, deadline - time.monotonic()))
        except OSError as exc:
            # A worker can already have exited, or the OS can refuse a new queue.
            logger.debug("Using timed wait for PDF parser: %s", type(exc).__name__)
    process.wait(timeout=max(0, deadline - time.monotonic()))


def read_pdf(
    raw: RawResource,
    *,
    deadline: float | None = None,
    first_page: int = 1,
    searching: bool = False,
) -> Document:
    """Isolate native PDF work so the scrape deadline can terminate it, not abandon a thread.

    `searching` (a read with a query) reads past the page cap to the end or the time limit.
    """
    if deadline is None:
        from hearth.reading.request_budget import request_deadline  # noqa: PLC0415 - adapter reads

        deadline = request_deadline(time.monotonic() + PDF_TIMEOUT_S)
    root = paths().home / "run" / "pdf"
    private_directory(root)
    base = _base(raw)
    with tempfile.TemporaryDirectory(dir=root) as temporary:
        directory = Path(temporary)
        raw.save(directory / "input", opener=private_file_opener)
        remaining = deadline - time.monotonic() - 0.05
        if remaining <= 0:
            return _failure(base, "timeout", "PDF parsing timed out")
        # The worker gets a wall-clock deadline: monotonic clocks are not shared by processes.
        stop = time.time() + remaining
        with (
            open(directory / "stderr.txt", "wb", opener=private_file_opener) as errors,
            subprocess.Popen(  # noqa: S603 - fixed interpreter/module, generated local path
                [
                    sys.executable,
                    "-P",
                    "-m",
                    "hearth.engine.pdf.reader",
                    str(directory),
                    str(stop),
                    str(first_page),
                    "search" if searching else "window",
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=errors,
                umask=0o077,  # The parser also writes its result and optional font warning.
                **child_context(),
            ) as process,
        ):
            try:
                _wait_for_parser(process, deadline - 0.05)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
                return _failure(base, "timeout", "PDF parsing timed out")
        # A successful parse can still have fallen back to PDFium's original glyphs.
        notice = directory / "font-warning.txt"
        if notice.is_file():
            logger.warning("%s", notice.read_text(encoding="utf-8").rstrip())
        output = directory / "document.json"
        if process.returncode or not output.is_file():
            kind, reason = _exit_reason(process.returncode, directory / "stderr.txt")
            logger.warning(
                "PDF parser failed (%s, exit %d) for %s", kind, process.returncode, raw.url
            )
            return _failure(base, kind, reason)
        return Document.model_validate_json(output.read_bytes())


def _worker(directory: Path, stop: float, first_page: int, *, searching: bool) -> None:
    raw = RawResource.load(directory / "input")
    # Carry only the reader's own diagnostic across the process boundary. Native stderr
    # can contain arbitrary messages from the PDF and is reserved for process failures.
    source_log = logging.getLogger(PdfSource.__module__)
    with closing(
        logging.FileHandler(directory / "font-warning.txt", encoding="utf-8", delay=True)
    ) as notice:
        notice.setLevel(logging.WARNING)
        source_log.addHandler(notice)
        try:
            document = _parse_pdf(raw, first_page, stop - time.time(), searching=searching)
        finally:
            source_log.removeHandler(notice)
    (directory / "document.json").write_text(document.model_dump_json())


if __name__ == "__main__":
    _worker(
        Path(sys.argv[1]),
        float(sys.argv[2]),
        int(sys.argv[3]),
        searching=sys.argv[4:5] == ["search"],
    )
