"""The reply's first lines for a read with a query: how much of the page it shows, and why."""

import json
import re

from hearth.answers.passages.blocks import PAGE_LABEL, context_copies
from hearth.answers.passages.counts import visible_words
from hearth.answers.passages.excerpt import Selection
from hearth.engine.adapters.official_view import RecordView
from hearth.engine.adapters.release_fields import release_field_answer
from hearth.models import Document
from hearth.output.document.notes import _match_notes, _searched_pages, _window_note
from hearth.output.document.status import _whole_read_line, cache_age
from hearth.output.page_downloads import downloads_line
from hearth.output.paging import _slice
from hearth.output.reply_text import _bounded, _delimiters, _line
from hearth.output.warning_text import ABSTRACT_PREVIEW, explanation
from hearth.reading.continuation import full_requested, still_loading
from hearth.structured.tree import exact_path
from hearth.tools.caller import scrape_step

_OUTSIDE = "matching lines from outside the main text are shown last."
_TEXT_READ = re.compile(r"^the text read \([\d,]+ words\)")


_SKIP_LINE = re.compile(r"^\[… [\d,]+ words skipped …\]$", re.M)


def _excerpt_count(body: str, chosen: Selection, total: int, opened: int, so_far: str = "") -> str:
    quoted = PAGE_LABEL.sub("", _SKIP_LINE.sub("", body))
    repeated = sum(
        visible_words(heading) * copies
        for heading, copies in context_copies(quoted, chosen.visible)
    )
    shown = min(total, opened + max(0, visible_words(quoted) - repeated))
    return f"about {shown:,} of {total:,} words{so_far}"


def _header(  # noqa: PLR0913 - one argument for each thing the first lines state
    doc: Document,
    query: str,
    chosen: Selection,
    limit: int,
    quoted: str,
    *,
    whole: bool,
    section: str | None,
    opening: str,
    why_whole: str,
    outside: bool,
) -> list[str]:
    """The reply's first lines: how much of the page it shows, and why."""
    excerpt = chosen.excerpt
    scope = _scope(doc)
    copy = f" from a copy read {cache_age(doc)} ago" if doc.cached else ""
    total = doc.stats.words if section is None else visible_words(doc.markdown)
    read = "main text" if outside else "text read"
    absence = _TEXT_READ.sub(f"the {read} ({total:,} words)", excerpt.absent, count=1)
    nothing = "Nothing matched the query"
    if outside:
        nothing = "Nothing in the main text matched the query"
        absence = f"{absence[:-1]}; {_OUTSIDE}" if absence else _OUTSIDE
    if whole:
        why = absence[:1].upper() + absence[1:]
        if not excerpt.matched:
            why = f"{nothing}: {absence}" if absence else f"{nothing}."
        # "It is short" is about the finished page, which nobody has seen yet.
        why = why or ("" if still_loading(doc) else why_whole)
        first = _whole_read_line(doc, section, total, copy, why, query, limit)
        return [first, *_notices(doc, chosen)]
    so_far = " read so far" if still_loading(doc) else ""
    counted = _excerpt_count(quoted, chosen, total, visible_words(opening), so_far)
    searched = _searched_pages(doc) if section is None else ""
    budget = f" Passage budget {limit:,} characters." if excerpt.budget_limited else ""
    lines = [
        f"Passages for {json.dumps(_bounded(_line(query), 320), ensure_ascii=False)} · "
        f"showing {counted}{scope}{copy}{searched}.{budget}"
    ]
    return [*lines, *_match_notes(chosen, absence, nothing), *_notices(doc, chosen)]


def _scope(doc: Document) -> str:
    # Batch search can already have shortened an oversized document on the daemon wire.
    if any(w.startswith("Document truncated at character ") for w in doc.diagnostics.warnings):
        return " in the received part of the page"
    return ""


def _notices(doc: Document, chosen: Selection) -> list[str]:
    excerpt = chosen.excerpt
    lines = []
    # The page may hold its numbers only in a chart and link them as a file (page_downloads.py).
    if (
        (not excerpt.matched or excerpt.absent)
        and ABSTRACT_PREVIEW not in doc.diagnostics.warnings
        and (downloads := downloads_line(doc.markdown, doc.final_url))
    ):
        lines.append(_bounded(downloads))
    if excerpt.note:
        lines.append(excerpt.note)
    if window := _window_note(doc, excerpt):
        lines.append(window)
    return lines


_TITLE_QUERY = re.compile(
    r"(?:what(?: is|'s) (?:the )?)?(?:page title|title of (?:the |this )?page)\??", re.I
)


def _record_field_lines(
    doc: Document, query: str, limit: int, record: RecordView | None
) -> list[str]:
    if (
        record is None
        and doc.title
        and _TITLE_QUERY.fullmatch(query.strip())
        and not full_requested()
    ):
        # The document header has already quoted the title, even when its body omits it.
        return [f"Read the page with {scrape_step('offset=0', '--offset 0')}."]
    if doc.meta.get("adapter_endpoint_failed") and exact_path(query):
        # Page prose cannot establish a value at an explicit path in the failed API record.
        return ["Warnings: site_api_unavailable", explanation("site_api_unavailable")]
    answer = release_field_answer(doc, query)
    if record and (identifier := record.identifier(query)):
        answer = record.reference + "\n\n" + identifier
        if len(answer) > limit:
            return []
    if not answer:
        return []
    opening, closing = _delimiters("page content")
    body, end = _slice(answer, limit, 0)
    note = ["Release fields truncated to the character limit."] if end < len(answer) else []
    return ["", opening, body, closing, *note]
