"""Which pages of a PDF a reply shows, and the line that offers a scanned one as a picture."""

import re
from collections.abc import Sequence

from hearth.models import Document
from hearth.output.document.opening import LABEL as OPENING_LABEL
from hearth.reading.continuation import next_read
from hearth.reading.page_pictures import asked_pictures
from hearth.reading.pdf_named import request
from hearth.tools.caller import scrape_step

_MARK = re.compile(r"^<!-- page (\d+)( \(OCR\))? -->$", re.M)
_SHOWN = re.compile(r"^(?:<!-- page (\d+)(?: \(OCR\))? -->|\[page (\d+)\])$", re.M)
# The first page of a window that gave no text (engine/pdf/reader.py, `_without_text`).
_FIRST = re.compile(r"Pages (\d+)-\d+ of the PDF")
_NAMED = 5  # Pages the line names; the reply's own page marks have the rest.
# Text that comes with the picture. A page is rarely longer, and Claude Code counts the text of
# a reply that holds a picture against its limit for tool output (code.claude.com/docs/en/mcp).
_CHARS = 8000


def _scans(markdown: str) -> frozenset[int]:
    """Pages read by OCR, and pages that gave no text at all."""
    marks = list(_MARK.finditer(markdown))
    ends = [*(mark.start() for mark in marks[1:]), len(markdown)]
    return frozenset(
        int(mark[1])
        for mark, end in zip(marks, ends, strict=True)
        if mark[2] or not markdown[mark.end() : end].strip()
    )


def _page_at(markdown: str, offset: int) -> tuple[int, ...]:
    """The page an offset of the document stands on."""
    page = 0
    for mark in _MARK.finditer(markdown):
        if mark.start() > offset and page:
            break
        page = int(mark[1])
    return (page,) if page else ()


def _shown(doc: Document, body: Sequence[str], start: int, query: str | None) -> tuple[int, ...]:
    """Pages with text in the reply: those the query names first, then in reading order."""
    parts = list(body)
    if OPENING_LABEL in parts:  # The label, two delimiters and the opening: no passage.
        at = parts.index(OPENING_LABEL)
        del parts[at : at + 4]
    marked = tuple(int(m[1] or m[2]) for m in _SHOWN.finditer("\n".join(parts)))
    if query is None:
        return tuple(dict.fromkeys((*_page_at(doc.markdown, start), *marked)))
    wanted = request(query)
    named = [n for n in marked if wanted and wanted.first <= n <= wanted.last]
    return tuple(dict.fromkeys((*named, *marked)))


def picture_lines(
    doc: Document, body: Sequence[str], start: int = 0, query: str | None = None
) -> list[str]:
    """How to look at a scanned page the reply shows. A call that asked for pictures gets its
    pages noted instead (daemon/page_pictures.py)."""
    if not doc.ok:
        if doc.block is None or doc.block.kind != "pdf_no_text_layer":
            return []
        window = _FIRST.match(doc.block.evidence)
        return [] if asked_pictures.get() else [_offer(int(window[1]) if window else 1)]
    if "<!-- page " not in doc.markdown:
        return []
    shown, scans = _shown(doc, body, start, query), _scans(doc.markdown)
    if asked := asked_pictures.get():
        first = (asked.first_page,) if query and asked.first_page > 1 else ()
        best = sorted(shown, key=lambda page: page not in scans) if query else shown[:1]
        asked.pages = tuple(dict.fromkeys((*first, *best)))
        return []
    pages = [page for page in shown if page in scans]
    if not pages:
        return []
    names = ", ".join(map(str, pages[:_NAMED]))
    if (more := len(pages) - _NAMED) > 0:
        names += f" and {more} more"
    which = f"Page {names}" if len(pages) == 1 else f"Pages {names}"
    return [f"{which}: no usable text layer. {_offer(pages[0])}"]


def _offer(page: int) -> str:
    step = next_read(first_page=page, max_chars=_CHARS, whole_page_picture=True) or scrape_step(
        f"first_page={page}, max_chars={_CHARS}, screenshots=true",
        f"--first-page {page} --max-chars {_CHARS} --screenshots",
    )
    return f"To see page {page} as a picture: {step}"
