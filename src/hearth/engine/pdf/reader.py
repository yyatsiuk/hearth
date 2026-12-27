"""PDF reading order using text blocks, column bands and font evidence."""

import hashlib
import json
import logging
import math
import os
import re
import select
import subprocess
import sys
import time
from bisect import bisect_right
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from pypdfium2 import PdfiumError

from hearth.cache import ocr_pages
from hearth.config import paths
from hearth.config.private_files import private_directory, private_file_opener
from hearth.engine.content import content_units
from hearth.engine.extract.doc_stats import stats
from hearth.engine.pdf import ocr as pdf_ocr
from hearth.engine.pdf.columns import ordered as _ordered
from hearth.engine.pdf.hands import AFTER, Hands, helpers
from hearth.engine.pdf.heading_series import HeadingSeries, cover_year_line, join_display_lines
from hearth.engine.pdf.ocr_layout import ocr_blocks
from hearth.engine.pdf.outline import Bookmark, Heading, Item, apply_bookmarks, bookmarks_by_page
from hearth.engine.pdf.parser_process import (
    PIPED,
    counted,
    diagnostic_host,
    exit_reason,
    log_font_warning,
    piped,
    spawn,
)
from hearth.engine.pdf.recognised import KeptPages, Recognised, recognise_page
from hearth.engine.pdf.side_by_side import Late, SideBySide, copies, side_by_side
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
from hearth.reading import pdf_named
from hearth.reading.focus import PDF_REPLY_FULL, PDF_SEARCH, current_focus
from hearth.reading.page_pictures import asked_pictures
from hearth.worker_process import scratch_directory

# Pages read per request. CPU time to page 300 was 4.7-8.9 s on 9 of 10 long PDFs measured
# on 2026-11-17, within the parse budget below; page 500 took up to 13.5 s (DESIGN.md 5).
# A read with a query has no page cap: it searches every page the time limit allows (a
# 480-page programme parsed whole in 4.5 s; its answer was on pages 305-312, 2026-11-30).
PDF_PAGE_CAP = 300
PDF_TIMEOUT_S = 15.0
_STOP_MARGIN_S = 0.5  # Parse time kept back to assemble and write a document stopped early.
# A query's reply ranks all the text read, after the parser has stopped: 0.6-0.9 s per million
# characters (2026-12-21). With only the margin above, 152 OCR pages ended as "Read timed out".
_RANK_S_PER_CHAR = 1.5e-6
# Further parsing once the pages read hold all a reply shows. A PDF that ends within it is
# read whole; a page begun within it may take as long again (a slow first OCR).
_FULL_S = 3.0
logger = logging.getLogger(__name__)
Recognise = Callable[[int, float], Recognised | None]
_SECTION_NUMBER = re.compile(r"\d+(?:\.\d+)+\.?\s+[^\W\d_]")


@dataclass(frozen=True, slots=True)
class _Laid:
    """A page's items in reading order: all that later steps need of the page."""

    items: tuple[Item, ...]
    body: float  # The size of its running text.
    height: float
    links: tuple[str, ...]


def _laid(page: PageContent, marks: tuple[Bookmark, ...]) -> _Laid:
    body = _body_size(page.blocks)
    blocks = tuple(part for block in page.blocks for part in split_headings(block, body))
    tables, blocks = page_tables(page.shapes, blocks, body)
    # Order a table's rectangle along with the text, so its caption stays in its page column.
    positions = {t.bbox: t for t in tables}
    markers = (_TextBlock(bbox=box) for box in positions)
    ordered = combine_table_blocks(_ordered((*blocks, *markers), page.width, body), body)
    items = tuple(positions[b.bbox] if not b.lines and b.bbox in positions else b for b in ordered)
    return _Laid(apply_bookmarks(items, marks), body, page.height, page.links)


def _nested(level: int, text: str, floor: int) -> int:
    """The level of a detected heading once bookmarked headings have started (floor > 0)."""
    if not level or not floor:
        return level
    # Bookmarks own the outline; unbookmarked "Chapter 2" labels and captions would split
    # sections (pdf-cam-techreport), so only numbered sections the tree omits stay, nested.
    return min(6, max(level, floor + 1)) if _SECTION_NUMBER.match(text) else 0


def _page_markdown(
    page: _Laid,
    floor: int,
    *,
    series: HeadingSeries,
    page_index: int,
    cover: bool,
    title: str,
) -> tuple[str, int, int, PageTables | None]:
    """Page Markdown, its word count, and the level of the last bookmarked heading so far."""
    items, body = page.items, page.body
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
    pages: tuple[str, ...]  # Markdown of each page read, in the file's order.
    words: int
    links: tuple[str, ...]  # Web links in page order.
    ocr: tuple[int, ...] = ()  # Page numbers (0-based) whose text came from OCR.
    ocr_late: int | None = None  # A page whose OCR did not finish before the time limit.
    wanted_ocr: bool = False  # A page had no usable text layer.
    full: bool = False  # The pages read hold all the reply shows.
    numbers: tuple[int, ...] = ()  # The page (0-based) of each entry in `pages`.
    stopped: bool = False  # The time or the reply ran out with pages still to read.
    plan: pdf_named.Plan | None = None  # Set when the pages of a named page came first.
    unarrived: bool = False  # Reading ended at a page that is not all here (RawResource.missing).


@dataclass(frozen=True, slots=True)
class _Got:
    laid: _Laid | None  # None when the time ran out before the page was ready.
    needs_ocr: bool = False
    recognised: bool = False
    waited: float = 0.0  # Seconds that say nothing about how long the next page takes to parse.
    unarrived: bool = False


@dataclass(slots=True)
class _Pages:
    """The pages of one read, laid out here or, for a long file, by copies of the parser."""

    pdf: PdfSource
    marks: dict[int, tuple[Bookmark, ...]]
    kept: KeptPages = field(default_factory=KeptPages)
    ahead: SideBySide | None = None
    # For a long scan: the helpers to start, given the pages to come, and those at work.
    start_hands: Callable[[Sequence[int], Recognise], Hands | None] | None = None
    hands: Hands | None = None
    coming: Sequence[int] = ()  # The pages this read goes through, in the file's order.
    scans: int = 0  # Pages in a row that had to be recognised now.

    def get(self, number: int, end: float, ocr_end: float, *, first: bool) -> _Got:
        """The page. One that wanted a byte that has not arrived is not given, whatever was read
        of it, and neither is a later one: PDFium may have kept a font or an object it read short.
        """
        missed = self.pdf.missed
        try:
            got = self._get(number, end, ocr_end, first=first)
        except PdfiumError:
            if self.pdf.missed == missed:
                raise
            return _Got(None, unarrived=True)
        return got if self.pdf.missed == missed else _Got(None, unarrived=True)

    def _get(self, number: int, end: float, ocr_end: float, *, first: bool) -> _Got:
        started = time.monotonic()
        # Once font inspection failed, one parser stops recovering glyphs. The copies that did
        # not meet the failure go on, so their pages can differ from here on.
        if self.ahead and not self.pdf.fonts_unreadable:
            try:
                if (laid := self.ahead.page(number, end)) is not None:
                    self.scans = 0  # A copy gives only pages with text of their own.
                    # The wait ends at the limit by itself, so it need not be foreseen.
                    return _Got(laid, waited=time.monotonic() - started)
            except Late:
                if not first:
                    return _Got(None)
                self.ahead = None  # Nothing to answer with yet: read on as without copies.
        waited = time.monotonic() - started  # For a copy that left the page to this parser.
        page = self.pdf.page(number)
        needs_ocr = not page.blocks or page.scanned
        if not needs_ocr or pdf_ocr.unavailable() is not None:
            self.scans = 0
            return _Got(self._laid(number, page), needs_ocr, waited=waited)
        # OCR's one-time engine load cannot predict the next page's parsing time.
        started = time.monotonic()
        found = self._recognised(number, ocr_end)
        waited += time.monotonic() - started
        if found is None:
            pdf_ocr.start_warm_up()
            return _Got(None, needs_ocr=True)
        width, height, lines = found
        if not (blocks := ocr_blocks(lines)):
            return _Got(self._laid(number, page), True, waited=waited)
        result = PageContent(width, blocks, (), page.links, height=height)
        return _Got(self._laid(number, result), True, True, waited)

    def _recognised(self, number: int, stop_at: float) -> Recognised | None:
        """The scanned page from an earlier read, a helper or this process; None out of time."""
        if (page := self.kept.load(number)) is not None:
            return page
        self.scans += 1
        if self.start_hands and self.coming and self.scans > AFTER:
            self.hands = self.start_hands(
                self.coming[bisect_right(self.coming, number) :], self._recognised_here
            )
            self.start_hands = None
        if self.hands:
            try:
                if (page := self.hands.page(number, stop_at)) is not None:
                    return page
            except Late:
                return None
        return self._recognised_here(number, stop_at)

    def _recognised_here(self, number: int, stop_at: float) -> Recognised | None:
        page = recognise_page(self.pdf, number, stop_at)
        if page:
            self.kept.save(number, page)
        return page

    def close(self) -> None:
        if self.hands:
            self.hands.close()

    def _laid(self, number: int, page: PageContent) -> _Laid:
        return _laid(page, self.marks.get(number, ()))

    def in_copy(self, number: int) -> _Laid | None:
        """The page as a copy of the parser gives it; None leaves it to the parser."""
        page = self.pdf.page(number)
        if not page.blocks or page.scanned:
            return None  # Text recognition is the parser's, with its helpers (hands.py).
        if self.pdf.fonts_unreadable:
            raise ValueError("Font inspection failed")  # The parser reads on and says so once.
        return self._laid(number, page)


def _window_bookmarks(pdf: PdfSource, window: range) -> dict[int, tuple[Bookmark, ...]]:
    # Bookmarks are placed by position only on the first PDF_PAGE_CAP pages, as in a window:
    # locating them costs a page load each (pdf_source.outline). Later pages of a search
    # match bookmark titles without a position.
    located = range(window.start, min(window.stop, window.start + PDF_PAGE_CAP))
    return bookmarks_by_page(pdf.outline(located), pdf.page_count)


def _arrived_bookmarks(raw: RawResource, window: range) -> dict[int, tuple[Bookmark, ...]]:
    """The bookmarks of a file with a gap: placed on their pages, or by title, or none.

    Read in a document of its own, so that nothing read short is left for the pages.
    """
    for located in (window, range(0)):
        with opened(raw.body, raw.missing) as pdf:
            if isinstance(pdf, Rejected):
                return {}
            try:
                marks = _window_bookmarks(pdf, located)
            except PdfiumError:
                continue
            if not pdf.missed:
                return marks
    return {}


def _positions(
    source: _Pages, window: range, plan: pdf_named.Plan | None, done: dict[int, str]
) -> Iterator[int]:
    """The window in order, or the pages the plan asks for, given those done so far."""
    if plan is None:
        source.coming = window
        yield from window
        return
    yield from (page - 1 for page in plan.start())  # None for a page past the end.
    while pages := plan.more(done):
        numbers = [page - 1 for page in pages]
        if plan.went_on:  # The named page did not answer: every other page is read.
            source.coming, source.scans = numbers, 0
        yield from numbers


def _pages_markdown(
    source: _Pages,
    window: range,
    stop_at: float,
    *,
    ranked: bool = False,
    shown: int | None = None,
    plan: pdf_named.Plan | None = None,
) -> _Read:
    """Pages of the window in order, stopping early when the next page might miss stop_at,
    or `_FULL_S` after they hold the `shown` characters. `ranked` text is a query's. With a
    `plan`, the pages it names come in its order, and it says whether to go on."""
    pages: list[str] = []
    numbers: list[int] = []
    done: dict[int, str] = {}  # Position (from 1) to text, for the plan.
    stopped = unarrived = False
    table_edges: list[PageTables | None] = []
    links: list[str] = []
    ocr: list[int] = []
    words = 0
    series = HeadingSeries(bookmarked=bool(source.marks))
    title = " ".join((source.pdf.title or "").casefold().split())
    floor = _floor_before(source.marks, window.start)
    slowest = 0.0
    wanted = False
    late: int | None = None
    held, full_at = 0, math.inf  # Characters read; when a full reply stops waiting for more.
    for number in _positions(source, window, plan, done):
        started = time.monotonic()
        end = stop_at - (_RANK_S_PER_CHAR * held if ranked else 0)
        # Twice the slowest page so far: one dense page can take seconds (pdf-cases tokio).
        if pages and (started >= full_at or started + 2 * slowest > end):
            stopped = True
            break
        got = source.get(number, end, min(end, full_at + _FULL_S), first=not pages)
        wanted = wanted or got.needs_ocr
        if got.laid is None:
            # A full reply does without it.
            late = number if got.needs_ocr and full_at == math.inf else None
            unarrived = got.unarrived
            stopped = not unarrived
            break
        if got.recognised:
            ocr.append(number)
        started += got.waited
        markdown, count, floor, edges = _page_markdown(
            got.laid,
            floor,
            series=series,
            page_index=len(pages),
            cover=number == 0,
            title=title,
        )
        table_edges.append(edges)
        pages.append(markdown)
        numbers.append(number)
        done[number + 1] = markdown
        links.extend(got.laid.links)
        words += count
        slowest = max(slowest, time.monotonic() - started)
        held += len(markdown)
        if shown is not None and held >= shown:
            full_at = min(full_at, time.monotonic() + _FULL_S)
    order = sorted(range(len(numbers)), key=numbers.__getitem__)
    pages = series.apply(pages)
    pages, table_edges = [pages[i] for i in order], [table_edges[i] for i in order]
    numbers.sort()
    if numbers and numbers[-1] - numbers[0] == len(numbers) - 1:  # Tables go on page to page.
        pages = join_continuations(pages, table_edges, numbers[0] + 1)
    if source.kept.directory and ocr:
        ocr_pages.prune()
    return _Read(
        tuple(pages),
        words,
        tuple(dict.fromkeys(links)),
        ocr=tuple(ocr),
        ocr_late=late,
        wanted_ocr=wanted,
        full=full_at < math.inf,
        numbers=tuple(numbers),
        stopped=stopped,
        plan=plan,
        unarrived=unarrived,
    )


def _plan(
    pdf: PdfSource, wanted: pdf_named.Request | None, first_page: int
) -> pdf_named.Plan | None:
    """The reading order for a named page of a scan; a page with text of its own needs none."""
    total = pdf.page_count
    if wanted is None or pdf_ocr.unavailable() is not None:
        return None
    probe = pdf.page(min(wanted.first, total) - 1)
    if probe.blocks and not probe.scanned:
        return None
    plan = pdf_named.Plan(wanted, total, first_page)
    plan.labelled = pdf.labelled(plan.named)
    return plan


def _named_meta(plan: pdf_named.Plan) -> dict[str, str]:
    elsewhere, by = (plan.labelled, "label") if plan.labelled else (plan.printed, "printed")
    return {
        "pdf_named": plan.wanted.key,
        "pdf_named_total": str(plan.total),
        **({"pdf_named_at": pdf_named.spans(elsewhere), "pdf_named_by": by} if elsewhere else {}),
        **({"pdf_named_on": "true"} if plan.went_on else {}),
    }


def save_bytes(raw: RawResource, suffix: str) -> Path:
    root = paths().out_dir
    private_directory(root)
    path = root / (hashlib.sha256(raw.body).hexdigest()[:24] + suffix)
    with open(path, "wb", opener=private_file_opener) as output:
        output.write(raw.body)
    return path


def saved_copy(raw: RawResource, suffix: str) -> str | None:
    """Where a file hearth cannot read was kept for another tool; a private one is not kept."""
    return None if raw.private else str(save_bytes(raw, suffix))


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


def _parse_pdf(  # noqa: PLR0913 - the worker's task, part by part
    raw: RawResource,
    first_page: int = 1,
    budget_s: float = PDF_TIMEOUT_S,
    *,
    searching: bool = False,
    shown: int | None = None,
    named: pdf_named.Request | None = None,
    keep: bool = False,
    spread: bool = False,
    others: int = 0,
    saved: Path | None = None,
) -> Document:
    """The window from `first_page`; with `searching`, every page to the end in the time.
    `shown` is how many characters the reply shows, when that is all the caller takes.
    `named` is the page a query asks for; `keep` keeps recognised pages for later reads.
    `spread` lets copies of this process lay out the pages of a long file; only the parser's
    own process may be copied. `others` is how many more parsers share the machine's cores.
    `saved` is where helpers find the file, to recognise the pages of a long scan."""
    stop_at = time.monotonic() + budget_s - _STOP_MARGIN_S
    base = _base(raw)
    try:
        with opened(raw.body, raw.missing) as pdf:
            if isinstance(pdf, Rejected):
                if raw.missing:  # Nothing is known of the file: no copy is saved or advised.
                    return _failure(base, "timeout", pdf.reason)
                if pdf.kind == "pdf_encrypted":
                    return _unsupported(base, raw, pdf.kind, pdf.reason)
                return _failure(base, pdf.kind, pdf.reason)
            total = pdf.page_count
            if first_page > total:
                reason = f"first_page {first_page} is past the end; the PDF has {total} pages"
                return _failure(base, "pdf_page_range", reason)
            last_page = total if searching else min(total, first_page - 1 + PDF_PAGE_CAP)
            window = range(first_page - 1, last_page)
            whole = raw.missing is None
            plan = _plan(pdf, named, first_page) if searching and whole else None
            shown = None if searching else shown
            source = _Pages(
                pdf,
                _window_bookmarks(pdf, window) if whole else _arrived_bookmarks(raw, window),
                KeptPages(ocr_pages.directory_for(raw.body) if keep else None),
            )

            def hands(line: Sequence[int], here: Recognise) -> Hands | None:
                count = helpers(len(line), others)
                if not saved or not count:
                    return None
                return Hands(saved, line, count, stop_at, source.kept, here)

            if shown is None and whole:  # A full reply ends the read early.
                source.start_hands = hands
            # A named page or a full reply ends the read early: pages ahead would be wasted.
            ahead = spread and plan is None and shown is None and whole
            count = copies(len(window), others) if ahead else 0
            with (
                closing(source),
                side_by_side(window, source.in_copy, stop_at, count) as source.ahead,
            ):
                read = _pages_markdown(
                    source, window, stop_at, ranked=searching, shown=shown, plan=plan
                )
            title = pdf.title
    except PdfiumError as exc:
        # A document that opens can still hold pages PDFium cannot load.
        return _failure(base, "invalid_pdf", f"Invalid PDF: {exc}")
    return _parsed_document(raw, base, read, window, total, title, searching=searching)


def _parsed_document(
    raw: RawResource,
    base: Document,
    read: _Read,
    window: range,
    total: int,
    title: str | None,
    *,
    searching: bool,
) -> Document:
    plan = read.plan
    numbers = [n + 1 for n in read.numbers]
    first_page = numbers[0] if numbers else window.start + 1
    last = numbers[-1] if numbers else window.start
    partial = len(numbers) < total
    gaps = bool(numbers) and last - first_page + 1 != len(numbers)
    if not any(read.pages):
        if raw.missing:
            return _failure(base, "timeout", "No page of the part that arrived gave text")
        return _without_text(base, raw, read, f"{first_page}-{last}" if partial else "")
    ocr = set(read.ocr)
    markdown = "\n\n".join(
        f"<!-- page {number}{' (OCR)' if number - 1 in ocr else ''} -->\n\n{text}"
        for number, text in zip(numbers, read.pages, strict=True)
    )
    meta = (
        {"pdf_pages": str(total), "pdf_first_page": str(first_page), "pdf_last_page": str(last)}
        if partial
        else {}
    )
    if partial and (plan or gaps):
        meta["pdf_read_pages"] = pdf_named.spans(numbers)
    if plan:
        meta |= _named_meta(plan)
    cut = not read.unarrived and (read.stopped if plan or gaps else last < window.stop)
    if searching and (
        (plan and partial) or cut or read.unarrived or len(read.pages) > PDF_PAGE_CAP
    ):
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
            "diagnostics": Diagnostics(
                warnings=(
                    *(("pdf_named_page",) if plan else ()),
                    *_warnings(read, partial=partial, cut=cut),
                )
            ),
        }
    )


def _warnings(read: _Read, *, partial: bool, cut: bool) -> tuple[str, ...]:
    warnings: tuple[str, ...] = ("pdf_pages_without_text",) if not all(read.pages) else ()
    if read.ocr:
        warnings += ("pdf_ocr",)
    if partial:
        warnings += ("pdf_partial",)
    if cut:
        warnings += (PDF_REPLY_FULL if read.full else "pdf_time_limit",)
    # Count extracted page text, excluding our synthetic page-number comments.
    if read.words < 50:
        warnings += ("thin_content",)
    return warnings


def _without_text(base: Document, raw: RawResource, read: _Read, pages: str) -> Document:
    """No page read gave text: say whether OCR was missing, found nothing or ran out of time."""
    if read.ocr_late is not None:
        page = read.ocr_late + 1
        reason = f"Text recognition (OCR) of page {page} did not finish before the time limit. "
        retry = f"Retry from page {page} with a longer time limit or read the saved PDF."
        if sys.platform == "darwin":
            reason += "The Mac may be preparing its text recognition; "
            reason += "a second try in about a minute usually works. "
            retry = f"Try again in about a minute, from page {page}."
        reason += "OCR returned text for 0 pages."
        doc = _failure(
            base,
            "timeout",
            reason,
            suggestion=retry,
        )
        return doc.model_copy(update={"saved_path": saved_copy(raw, ".pdf")})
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
            "saved_path": saved_copy(raw, ".pdf"),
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
    shown: int | None = None,
    keep: bool = True,
) -> Document:
    """Isolate native PDF work so the scrape deadline can terminate it, not abandon a thread.

    `searching` (a read with a query) reads past the page cap to the end or the time limit;
    `shown` lets any other read stop once its reply is full. `keep` is off for a download a
    signed-in browser made. Its recognised pages are not kept, nor are those of a `no-store`
    response; the reading says so, for a later view made from its bytes alone.
    """
    keep = keep and raw.storable and raw.missing is None
    if (pictures := asked_pictures.get()) is not None and raw.missing is None and not raw.private:
        pictures.raw = raw
    if deadline is None:
        from hearth.reading.request_budget import request_deadline  # noqa: PLC0415 - adapter reads

        deadline = request_deadline(time.monotonic() + PDF_TIMEOUT_S)
    if raw.private:
        return _read_piped(raw, deadline, first_page, searching=searching, shown=shown)
    root = paths().home / "run" / "pdf"
    private_directory(root)
    base = _base(raw)
    with scratch_directory(root) as directory, counted(directory) as others:
        raw.save(directory / "input", opener=private_file_opener)
        focus = current_focus.get() if searching else None
        wanted = pdf_named.request(focus.query, first_page) if focus else None
        task = {"named": asdict(wanted) if wanted else None, "keep": keep, "others": others}
        with open(
            directory / "task.json", "w", encoding="utf-8", opener=private_file_opener
        ) as out:
            json.dump(task, out)
        remaining = deadline - time.monotonic() - 0.05
        if remaining <= 0:
            return _failure(base, "timeout", "PDF parsing timed out")
        # The worker gets a wall-clock deadline: monotonic clocks are not shared by processes.
        stop = time.time() + remaining
        with spawn(directory, stop, first_page, searching=searching, shown=shown) as process:
            try:
                _wait_for_parser(process, deadline - 0.05)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
                return _failure(base, "timeout", "PDF parsing timed out")
        # A successful parse can still have fallen back to PDFium's original glyphs.
        log_font_warning(directory, logger)
        output = directory / "document.json"
        if process.returncode or not output.is_file():
            kind, reason = exit_reason(process.returncode, directory / "stderr.txt")
            logger.warning(
                "PDF parser failed (%s, exit %d) for %s",
                kind,
                process.returncode,
                diagnostic_host(raw.url),
            )
            return _failure(base, kind, reason)
        document = Document.model_validate_json(output.read_bytes())
        count = document.meta.get("pdf_ocr_pages", "")
        if re.fullmatch(r"[0-9]{1,10}", count):
            logger.info("PDF OCR returned text for %d pages", int(count))
        if keep:
            return document
        return document.model_copy(update={"meta": {**document.meta, ocr_pages.UNKEPT: "true"}})


def _read_piped(
    raw: RawResource, deadline: float, first_page: int, *, searching: bool, shown: int | None
) -> Document:
    """`read_pdf` for a private file: no scratch folder, no kept pages and no helpers, which
    find the file by its path."""
    base = _base(raw)
    focus = current_focus.get() if searching else None
    wanted = pdf_named.request(focus.query, first_page) if focus else None
    with counted(Path(f"piped-{id(raw)}")) as others:  # A name for the count; no such folder.
        remaining = deadline - time.monotonic() - 0.05
        task = {
            "url": raw.url,
            "final_url": raw.final_url,
            "status": raw.status,
            "fetched_at": raw.fetched_at.isoformat(),
            "first_page": first_page,
            "stop": time.time() + remaining,
            "searching": searching,
            "shown": shown,
            "named": asdict(wanted) if wanted else None,
            "others": others,
        }
        try:
            code, output = piped(json.dumps(task).encode(), raw.body, remaining)
        except subprocess.TimeoutExpired:
            return _failure(base, "timeout", "PDF parsing timed out")
    if code or not output:
        kind, reason = exit_reason(code, Path(os.devnull))
        logger.warning(
            "PDF parser failed (%s, exit %d) for %s", kind, code, diagnostic_host(raw.url)
        )
        return _failure(base, kind, reason)
    return Document.model_validate_json(output)


def _piped_worker() -> None:
    task = json.loads(sys.stdin.buffer.readline())
    raw = RawResource(
        task["url"],
        task["final_url"],
        task["status"],
        {},
        sys.stdin.buffer.read(),
        datetime.fromisoformat(task["fetched_at"]),
        private=True,
    )
    document = _parse_pdf(
        raw,
        task["first_page"],
        task["stop"] - time.time(),
        searching=task["searching"],
        shown=task["shown"],
        named=task["named"] and pdf_named.Request(**task["named"]),
        spread=True,
        others=task["others"],
    )
    sys.stdout.buffer.write(document.model_dump_json().encode())


def _worker(
    directory: Path, stop: float, first_page: int, *, searching: bool, shown: int | None
) -> None:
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
            budget_s = stop - time.time()
            task = json.loads((directory / "task.json").read_text(encoding="utf-8"))
            wanted = task["named"] and pdf_named.Request(**task["named"])
            document = _parse_pdf(
                raw,
                first_page,
                budget_s,
                searching=searching,
                shown=shown,
                named=wanted,
                keep=task["keep"],
                spread=True,
                others=task["others"],
                saved=directory / "input",
            )
        finally:
            source_log.removeHandler(notice)
    (directory / "document.json").write_bytes(document.model_dump_json().encode())


if __name__ == "__main__":
    if sys.argv[1:] == [PIPED]:
        _piped_worker()
        sys.exit()
    _worker(
        Path(sys.argv[1]),
        float(sys.argv[2]),
        int(sys.argv[3]),
        searching=sys.argv[4:5] == ["search"],
        shown=int(sys.argv[5]) if sys.argv[5:] else None,
    )
