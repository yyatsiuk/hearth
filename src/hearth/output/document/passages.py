"""The reply to a read that carries a query."""

import json
import re
import shlex
from collections import Counter
from dataclasses import dataclass

from hearth.answers.passages.blocks import context_copies, prefix
from hearth.answers.passages.counts import visible_text, visible_words
from hearth.answers.passages.excerpt import Excerpt, Selection
from hearth.answers.passages.history import History, remember
from hearth.answers.passages.page_map import MAP_CHARS
from hearth.answers.passages.prose_sections import broad_context
from hearth.answers.passages.ranking import lexical_matcher
from hearth.answers.passages.select import selection
from hearth.engine.adapters.official_view import RecordView
from hearth.engine.adapters.release_fields import release_field_answer
from hearth.engine.content import has_cjk
from hearth.models import Document
from hearth.output.document.status import cache_age
from hearth.output.page_downloads import downloads_line
from hearth.output.paging import _slice
from hearth.output.reply_text import _bounded, _delimiters, _line
from hearth.output.warning_text import (
    ABSTRACT_PREVIEW,
    explanation,
    marked_incomplete,
)
from hearth.reading.continuation import full_requested, next_read
from hearth.reading.focus import PDF_SEARCH
from hearth.structured.tree import exact_path
from hearth.tools.caller import arg, command, scrape_step, sizing, words


def _record_content(content: str, record: RecordView | None) -> list[str]:
    if record is None:
        return [content]
    opening, closing = _delimiters("page content")
    return [opening, content, closing]


def _cited_selection(
    markdown: str,
    query: str,
    limit: int,
    citation: str,
    names: dict[int, str] | None,
    seen: History | None,
) -> Selection:
    """Passages for the room a record's citation leaves."""
    if not citation:
        return selection(markdown, query, limit, names=names, seen=seen)
    title, _, lines = citation.partition("\n\n")
    # An excerpt under the document's own title carries that title as its first heading,
    # and the reply prints it once. Charge it once, so the passages keep that room.
    lean = selection(markdown, query, limit - len(lines) - 2, names=names, seen=seen)
    if lines and title in lean.excerpt.text.split("\n\n"):
        return lean
    return selection(markdown, query, limit - len(citation) - 2, names=names, seen=seen)


_PASSAGE_CHARS = 4600
_CONTEXT_CHARS = 8500


@dataclass(frozen=True, slots=True)
class PassageLimits:
    initial: int
    ceiling: int

    @classmethod
    def for_read(cls, requested: int | None, default: int) -> "PassageLimits":
        ceiling = default if requested is None else requested
        initial = (
            min(ceiling, _PASSAGE_CHARS) if requested is None and not full_requested() else ceiling
        )
        return cls(initial, ceiling)


def _context_limit(query: str, result: Selection, ceiling: int, markdown: str) -> int:
    excerpt = result.excerpt
    if excerpt.update_omission or re.search(r"^#{1,6} accepted answer\s*$", markdown, re.I | re.M):
        return min(ceiling, _CONTEXT_CHARS)
    if not excerpt.matched or has_cjk(query):
        # Script queries already rank shared character runs instead of space-separated terms.
        return _PASSAGE_CHARS
    match = lexical_matcher(query)
    terms = match(query).terms
    if not terms:
        return _PASSAGE_CHARS
    best = max(
        (len(match(prefix(None, b) + b.text).terms & terms) for b in result.visible), default=0
    )
    # A question paraphrasing the source can scatter its few shared words across unrelated
    # paragraphs. Preserve the wider reading when no single passage accounts for half of it.
    if best * 2 < len(terms):
        covered = len(match(excerpt.text).terms & terms)
        return ceiling if covered * 2 < len(terms) else min(ceiling, _CONTEXT_CHARS)
    # Questions with multiple parts can require evidence from different sections.
    if (excerpt.budget_limited and best * 3 <= 2 * len(terms)) or re.search(
        r"\b(?:why|and (?:how|what|when|where|who|which)|both|versus|changes)\b", query, re.I
    ):
        return min(ceiling, _CONTEXT_CHARS)
    return _PASSAGE_CHARS


def _query_selection(
    markdown: str,
    query: str,
    limits: PassageLimits,
    citation: str,
    names: dict[int, str] | None,
    seen: History | None,
) -> tuple[Selection, int]:
    limit = limits.initial
    result = _cited_selection(markdown, query, limit, citation, names, seen)
    if limit < limits.ceiling and len(markdown) > limit:
        expanded = _context_limit(query, result, limits.ceiling, markdown)
        if expanded > limit:
            wider = _cited_selection(markdown, query, expanded, citation, names, seen)
            if (
                expanded <= _CONTEXT_CHARS
                or len(wider.excerpt.text) + len(citation) + 2 <= _CONTEXT_CHARS
            ):
                result, limit = wider, min(expanded, _CONTEXT_CHARS)
            elif not citation and (overview := broad_context(wider, query, _CONTEXT_CHARS)):
                result, limit = overview, _CONTEXT_CHARS
            else:
                limit = _CONTEXT_CHARS
                result = _cited_selection(markdown, query, limit, citation, names, seen)
    if not result.excerpt.matched and not full_requested() and len(result.excerpt.text) > MAP_CHARS:
        limit = min(limit, MAP_CHARS + (len(citation) + 2 if citation else 0))
        result = _cited_selection(markdown, query, limit, citation, names, seen)
    return result, limit


_TITLE_QUERY = re.compile(
    r"(?:what(?: is|'s) (?:the )?)?(?:page title|title of (?:the |this )?page)\??", re.I
)

_TEXT_READ = re.compile(r"^the text read \([\d,]+ words\)")


_SKIP_LINE = re.compile(r"^\[… [\d,]+ words skipped …\]$", re.M)


def _excerpt_count(body: str, chosen: Selection, total: int) -> str:
    quoted = _SKIP_LINE.sub("", body)
    repeated = sum(
        visible_words(heading) * copies
        for heading, copies in context_copies(quoted, chosen.visible)
    )
    shown = min(total, max(0, visible_words(quoted) - repeated))
    return f"about {shown:,} of {total:,} words"


# A query may return every word acquired from an incomplete source.
_PARTIAL_READ = frozenset(
    {
        ABSTRACT_PREVIEW,
        "possible_paywall",
        "pdf_partial",
        "pdf_time_limit",
        "pdf_pages_without_text",
        "incomplete_comments",
        "virtualized_content_limit",
        "connected_browser_incomplete",
        "connected_subscription_preview",
        "board_list_not_read",
        "no_transcript",
    }
)


def _matched_reason(markdown: str, query: str, limit: int, subject: str) -> str:
    # A posting's pay block can answer "salary" even when the block exceeds the budget.
    if len(markdown) > limit:
        return "No single passage stood out."
    # Raw HTML can hide text. Keep query punctuation literal (C# is different from C).
    if "<" not in markdown:
        words = query.lower().split()
        printed = {word.rstrip(".,;:!?") for word in visible_text(markdown).lower().split()}
        if words and printed.issuperset(words):
            where = "on" if subject == "page" else "in"
            return f"The query's words appear {where} the {subject}, which fits the passage budget."
    return f"No passage stood out, and the {subject} fits the passage budget."


def _whole_read_line(
    doc: Document, section: str | None, total: int, copy: str, why: str, query: str, limit: int
) -> str:
    target = "the whole section" if section else "the whole document"
    subject = "section" if section else "page"
    if doc.content_type == "office" and doc.markdown.startswith("## Sheet: "):
        if not section and "the rest of the sheet is not included." in doc.markdown:
            target = "the whole spreadsheet preview"
        if not why:
            why = "This format has no passages."
    elif marked_incomplete(doc) or _PARTIAL_READ.intersection(doc.diagnostics.warnings):
        target = "all the text read in this section" if section else "all the text read"
        subject = "text read"
    if not why:
        why = (
            "The full view was requested."
            if full_requested()
            else _matched_reason(doc.markdown, query, limit, subject)
        )
    return f"Showing {target} ({total:,} words){copy}. {why}"


def _with_citation(text: str, citation: str, *, section: bool) -> tuple[str, str]:
    """The delivered body and the part of it belonging to the selected page or section."""
    if not citation:
        return text, text
    reference = citation.split("\n\n")
    paragraphs = text.split("\n\n")
    cited = set(reference)
    rest = [p for p in paragraphs if p and p not in cited]
    body = "\n\n".join([citation, *rest])
    if not section:
        return body, body
    # The citation precedes even a section from elsewhere in the record. Credit only
    # occurrences in this excerpt, retaining their section order for the whole-section check.
    left = Counter(reference)
    kept = []
    for p in paragraphs:
        if p not in cited or left[p]:
            kept.append(p)
            if p in cited:
                left[p] -= 1
    return body, "\n\n".join(kept)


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


def _passage_lines(
    doc: Document,
    query: str,
    limits: PassageLimits,
    seen: History | None,
    names: dict[int, str] | None,
    record: RecordView | None = None,
    section: str | None = None,
) -> list[str]:
    limit = limits.initial
    if section is None and (field_lines := _record_field_lines(doc, query, limit, record)):
        return field_lines
    citation = record.reference if record else ""
    if len(citation) + 2 >= limit:
        citation = ""
    chosen, limit = _query_selection(doc.markdown, query, limits, citation, names, seen)
    excerpt = chosen.excerpt
    if seen is not None:
        remember(seen, chosen.visible, _line(doc.url))
    # Batch search can already have shortened an oversized document on the daemon wire.
    scope = (
        " in the received part of the page"
        if any(w.startswith("Document truncated at character ") for w in doc.diagnostics.warnings)
        else ""
    )
    body, quoted = _with_citation(excerpt.text, citation, section=section is not None)
    copy = f" from a copy read {cache_age(doc)} ago" if doc.cached else ""
    total = doc.stats.words if section is None else visible_words(doc.markdown)
    absence = _TEXT_READ.sub(f"the text read ({total:,} words)", excerpt.absent, count=1)
    # Reassembled blocks may differ only in whitespace. Equal word counts alone can
    # also describe a clipped excerpt or a fragment received on the daemon wire.
    whole = not scope and (quoted == doc.markdown or quoted.split() == doc.markdown.split())
    if whole:
        why = absence[:1].upper() + absence[1:]
        if not excerpt.matched:
            why = (
                f"Nothing matched the query: {absence}" if absence else "Nothing matched the query."
            )
        lines = [_whole_read_line(doc, section, total, copy, why, query, limit)]
    else:
        counted = _excerpt_count(quoted, chosen, total)
        budget = f" Passage budget {limit:,} characters." if excerpt.budget_limited else ""
        lines = [
            f"Passages for {json.dumps(_bounded(_line(query), 320), ensure_ascii=False)} · "
            f"showing {counted}{scope}{copy}.{budget}"
        ]
        lines.extend(_match_notes(chosen, absence))
    # The page may hold its numbers only in a chart and link them as a file (page_downloads.py).
    if (
        (not excerpt.matched or excerpt.absent)
        and ABSTRACT_PREVIEW not in doc.diagnostics.warnings
        and (downloads := downloads_line(doc.markdown, doc.final_url))
    ):
        lines.append(_bounded(downloads))
    if excerpt.note:
        lines.append(excerpt.note)
    lines.extend(_quoted_passage(body, chosen.outside_gaps))
    if chosen.earlier:
        lines.append(_bounded("Repeated passages already shown in: " + ", ".join(chosen.earlier)))
    if excerpt.more or excerpt.more_sections:
        choices = _section_choices(
            excerpt.more, excerpt.more_sections, partial=excerpt.budget_limited
        )
        lines.extend(_record_content(choices, record))
    if not whole:
        lines.extend(_passage_continuation(doc, chosen))
    if sizing() or (not whole and _omitted(chosen, scope)):
        lines.append(_passage_footer(excerpt))
    return lines


def _passage_continuation(doc: Document, chosen: Selection) -> list[str]:
    if sizing() or command() != "scrape":
        return []
    excerpt = chosen.excerpt
    if excerpt.next_offset is not None:
        offset = excerpt.next_offset
        if step := next_read(offset=offset, without_query=True):
            return ["Next: " + step]
        return [f"Read on with {arg('offset', offset)} and omit {arg('query')}."]
    if excerpt.matched and chosen.visible and not excerpt.more:
        block = chosen.visible[0]
        # A row projection or a prefixed fact record may have different source offsets.
        anchor = block.read_anchor or block.linked_text or block.text
        offset = doc.markdown.find(anchor, block.start)
        if offset < 0:
            offset = max(0, doc.markdown.find(anchor))
        if doc.meta.get(PDF_SEARCH) == "true":
            pages = re.finditer(
                r"^<!-- page (\d+)(?: \(OCR\))? -->$", doc.markdown[: offset + 1], re.M
            )
            first = next((m[1] for m in reversed(list(pages))), doc.meta.get("pdf_first_page", "1"))
            step = (
                next_read(first_page=int(first), without_query=True) if first.isdecimal() else None
            )
            hint = f"Read in context with {arg('first_page', first)} and omit {arg('query')}."
            return ["Next: " + step if step else hint]
        return [f"Read in context with {arg('offset', offset)} and omit {arg('query')}."]
    return []


def _match_notes(chosen: Selection, absence: str) -> list[str]:
    """What a partial selection missed and how the caller can continue."""
    excerpt = chosen.excerpt
    lines = []
    if not excerpt.matched:
        what = (
            " Showing the page's headings, each with its first line."
            if excerpt.outline
            else " Showing the page start."
        )
        absent = f": {absence}" if absence else "."
        lines.append("Nothing matched the query" + absent + (what if excerpt.text else ""))
        if excerpt.shown_words < excerpt.total_words:
            section_hint = "section (CLI: --section)" if sizing() else arg("section")
            lines.append(
                f"Next step: ask again with words this page uses, read one heading's section"
                f" with {section_hint}, or omit {arg('query')} to read the page in order."
                if command() == "scrape"
                else "Read a heading with " + scrape_step('section="N"', "--section N") + "."
            )
    elif not chosen.visible and not chosen.earlier:
        lines.append("No matching block fits the character budget.")
    if excerpt.matched and absence:
        lines.append(absence[0].upper() + absence[1:])
    return lines


def _section_choices(more: tuple[str, ...], count: int, *, partial: bool = False) -> str:
    label = (
        f"{count} more matching section{'s' if count != 1 else ''}"
        if count
        else "More matching sections"
    )
    if partial and count:
        label = f"More matches in {count} section{'s' if count != 1 else ''}"
    if not more:
        return label + "."
    if command() != "scrape":
        label = (label if count else "More") + words(" with scrape", " with hearth scrape URL")
    selectors = (
        words("section=" + json.dumps(s, ensure_ascii=False), "--section " + shlex.quote(s))
        for s in more
    )
    return _bounded(label + ": " + ", ".join(selectors) + ".")


def _omitted(chosen: Selection, scope: str) -> bool:
    excerpt = chosen.excerpt
    return bool(
        excerpt.clipped
        or excerpt.shown_words < excerpt.total_words
        or excerpt.omitted_items
        or excerpt.omitted_rows
        or excerpt.update_omission
        or chosen.earlier
        or scope
    )


def _quoted_passage(body: str, gaps: tuple[str, str]) -> list[str]:
    opening, closing = _delimiters("page content")
    before, after = gaps
    lines = [""]
    if before:
        lines.append(before)
    lines.extend((opening, body, closing))
    if after:
        lines.append(after)
    return lines


def _passage_footer(excerpt: Excerpt) -> str:
    if excerpt.update_omission:
        return f"{excerpt.update_omission} {_save_step(rows=True)} to write every update."
    omitted = [
        f"{count:,} {label}{'s' if count != 1 else ''} omitted."
        for count, label in (
            (excerpt.omitted_rows, "table row"),
            (excerpt.omitted_items, "list item"),
        )
        if count
    ]
    next_step = (
        f"{_save_step(rows=True)} to write every row."
        if excerpt.omitted_rows
        else f"{_save_step()} to write the whole page."
    )
    return " ".join([*omitted, next_step])


def _save_step(*, rows: bool = False) -> str:
    if sizing():
        return (
            "Use save_to without section or query (CLI: -o FILE)"
            if rows
            else "Use save_to without section (CLI: -o)"
        )
    if command() != "scrape":
        return "Use " + scrape_step('save_to="p.md"', "-o FILE")
    step = f"Use {arg('save_to')} without {arg('section')}"
    return step + f" or {arg('query')}" if rows else step
