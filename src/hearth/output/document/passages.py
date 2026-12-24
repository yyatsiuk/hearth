"""The reply to a read that carries a query."""

import json
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass

from hearth.answers.passages.blocks import PAGE_LABEL, Block, context_copies, prefix
from hearth.answers.passages.counts import visible_words
from hearth.answers.passages.excerpt import Selection
from hearth.answers.passages.history import History, remember
from hearth.answers.passages.label_above import values_under_labels
from hearth.answers.passages.page_map import MAP_CHARS
from hearth.answers.passages.prose_sections import broad_context
from hearth.answers.passages.ranking import lexical_matcher
from hearth.answers.passages.select import selection
from hearth.engine.adapters.official_view import RecordView
from hearth.engine.adapters.release_fields import release_field_answer
from hearth.engine.content import has_cjk
from hearth.models import Document
from hearth.output.document.from_offset import base_offset
from hearth.output.document.notes import (
    _match_notes,
    _passage_footer,
    _searched_pages,
    _section_choices,
    _window_note,
)
from hearth.output.document.outside import LABEL, outside_lines
from hearth.output.document.status import _whole_read_line, cache_age
from hearth.output.link_text import PageLinks, Room, Shortened
from hearth.output.page_downloads import downloads_line
from hearth.output.paging import _slice
from hearth.output.reply_text import _bounded, _delimiters, _line
from hearth.output.warning_text import (
    ABSTRACT_PREVIEW,
    explanation,
)
from hearth.reading.continuation import full_requested, next_read
from hearth.reading.focus import PDF_SEARCH
from hearth.structured.tree import exact_path
from hearth.tools.caller import arg, command, scrape_step, sizing


def _cited_selection(
    markdown: str,
    query: str,
    limit: int,
    citation: str,
    names: dict[int, str] | None,
    seen: History | None,
    *,
    use_miss_budget: bool = False,
) -> Selection:
    """Passages for the room a record's citation leaves."""

    def choose(room: int) -> Selection:
        return selection(
            markdown, query, room, names=names, seen=seen, use_miss_budget=use_miss_budget
        )

    if not citation:
        return choose(limit)
    title, _, lines = citation.partition("\n\n")
    # An excerpt under the document's own title carries that title as its first heading,
    # and the reply prints it once. Charge it once, so the passages keep that room.
    lean = choose(limit - len(lines) - 2)
    if lines and title in lean.excerpt.text.split("\n\n"):
        return lean
    return choose(limit - len(citation) - 2)


# On 135 public questions, 4,000 lost 3 answers and 3,200 lost 9 at the same upper limit.
_PASSAGE_CHARS = 4600
# 8,500 retained every answer; 6,500 lost 9. 36 widened, 15 needed it (DESIGN section 8).
_CONTEXT_CHARS = 8500


@dataclass(frozen=True, slots=True)
class PassageLimits:
    initial: int
    ceiling: int
    use_defaults: bool

    @classmethod
    def for_read(cls, requested: int | None, default: int) -> "PassageLimits":
        ceiling = default if requested is None else requested
        use_defaults = requested is None and not full_requested()
        initial = min(ceiling, _PASSAGE_CHARS) if use_defaults else ceiling
        return cls(initial, ceiling, use_defaults)


def _context_limit(query: str, result: Selection, ceiling: int, markdown: str) -> int:
    excerpt = result.excerpt
    # A later update or accepted reply can correct the first post (3 widened, 3 needed).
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
    # paragraphs. Partial coverage widened 8 (2 needed); low collective coverage 7 (4 needed).
    if best * 2 < len(terms):
        covered = len(match(excerpt.text).terms & terms)
        return ceiling if covered * 2 < len(terms) else min(ceiling, _CONTEXT_CHARS)
    # An omitted competitor widened 12 (5 needed); explicit multi-part wording widened 6 (1 needed).
    competing = excerpt.budget_limited and excerpt.more_sections and best * 3 <= 2 * len(terms)
    multiple = best < len(terms) and re.search(
        r"\b(?:and (?:how|what|when|where|who|which)|both|versus|changes)\b", query, re.I
    )
    if competing or multiple:
        return min(ceiling, _CONTEXT_CHARS)
    return _PASSAGE_CHARS


def query_selection(
    markdown: str,
    query: str,
    limits: PassageLimits,
    citation: str,
    names: dict[int, str] | None,
    seen: History | None,
) -> tuple[Selection, int]:
    limit = limits.initial
    ordinary = None
    ordinary_size = 0
    if limit < len(markdown) <= limits.ceiling:
        # Ranking the whole fitting guide can identify a short answer across sections.
        ordinary = _cited_selection(markdown, query, limits.ceiling, citation, names, seen)
        ordinary_size = len(with_citation(ordinary.excerpt.text, citation, section=False)[0])
        if ordinary.excerpt.matched and ordinary_size <= limit:
            return ordinary, limit
    result = _cited_selection(
        markdown, query, limit, citation, names, seen, use_miss_budget=not limits.use_defaults
    )
    if limit < limits.ceiling and len(markdown) > limit:
        expanded = _context_limit(query, result, limits.ceiling, markdown)
        if expanded > limit:
            wider = (
                ordinary
                if expanded == limits.ceiling and ordinary
                else _cited_selection(markdown, query, expanded, citation, names, seen)
            )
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
            # A fitting guide's compact answer can also fit only after widening.
            if ordinary and ordinary.excerpt.matched and ordinary_size <= limit:
                expanded_text, _ = with_citation(result.excerpt.text, citation, section=False)
                if ordinary_size < len(expanded_text):
                    return ordinary, limit
    if limits.use_defaults and not result.excerpt.matched and len(result.excerpt.text) > MAP_CHARS:
        limit = min(limit, MAP_CHARS + (len(citation) + 2 if citation else 0))
        result = _cited_selection(markdown, query, limit, citation, names, seen)
    return result, limit


def with_citation(text: str, citation: str, *, section: bool) -> tuple[str, str]:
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


def _record_content(content: str, record: RecordView | None) -> list[str]:
    if record is None:
        return [content]
    opening, closing = _delimiters("page content")
    return [opening, content, closing]


_TITLE_QUERY = re.compile(
    r"(?:what(?: is|'s) (?:the )?)?(?:page title|title of (?:the |this )?page)\??", re.I
)

_TEXT_READ = re.compile(r"^the text read \([\d,]+ words\)")


_SKIP_LINE = re.compile(r"^\[… [\d,]+ words skipped …\]$", re.M)


def _excerpt_count(body: str, chosen: Selection, total: int) -> str:
    quoted = PAGE_LABEL.sub("", _SKIP_LINE.sub("", body))
    repeated = sum(
        visible_words(heading) * copies
        for heading, copies in context_copies(quoted, chosen.visible)
    )
    shown = min(total, max(0, visible_words(quoted) - repeated))
    return f"about {shown:,} of {total:,} words"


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


UNCHANGED = Shortened("", False, False)


def _grown(
    baseline: Selection,
    limit: int,
    room: Room,
    select: Callable[[int], Selection],
) -> tuple[Selection, Room]:
    """The baseline, or a selection that fills the same budget with more of the page.

    The budget (and its widening) was decided on the stored text, as it always was. Passages
    are ranked on the stored text too, so only the room they fill grows: by the page's own ratio
    of stored to shown characters, then corrected up to twice when the chosen passages carry more
    or fewer addresses than the page as a whole. What is shown never exceeds the budget.
    """
    best, best_room, best_size = baseline, Room(room.links), room.size(baseline.excerpt.text)
    current: Room | None = room
    for _ in range(3):
        if current is None or best_size * 100 >= limit * 92:
            break
        trial = select(current.grow(limit))
        shown = current.size(trial.excerpt.text)
        if best_size < shown <= limit:
            best, best_room, best_size = trial, current, shown
        current = current.adjusted(shown, limit)
    return best, best_room


def _passage_lines(  # noqa: PLR0913 - the read, its limits and each way the reply is shaped
    doc: Document,
    query: str,
    limits: PassageLimits,
    seen: History | None,
    names: dict[int, str] | None,
    record: RecordView | None = None,
    section: str | None = None,
    *,
    links: PageLinks | None = None,
) -> tuple[list[str], Shortened]:
    """The reply's lines, and which short link forms they use."""
    limit = limits.initial
    if section is None and (field_lines := _record_field_lines(doc, query, limit, record)):
        return field_lines, UNCHANGED
    citation = record.reference if record else ""
    if len(citation) + 2 >= limit:
        citation = ""
    # Quoted passages drop footnote addresses even where other links stay whole.
    if record is None:
        links = links.quoting() if links else PageLinks.footnotes(doc.url, doc.final_url)

    chosen, limit = query_selection(doc.markdown, query, limits, citation, names, seen)
    # A record's citation is charged in shown characters; its pages are not shortened.
    room = Room.for_page(doc.markdown, None if citation else links)
    if room.links and chosen.excerpt.text != doc.markdown:
        chosen, room = _grown(
            chosen,
            limit,
            room,
            lambda chars: _cited_selection(
                doc.markdown, query, chars, "", names, seen, use_miss_budget=not limits.use_defaults
            ),
        )
    excerpt = chosen.excerpt
    if seen is not None:
        remember(seen, chosen.visible, _line(doc.url))
    # Batch search can already have shortened an oversized document on the daemon wire.
    scope = (
        " in the received part of the page"
        if any(w.startswith("Document truncated at character ") for w in doc.diagnostics.warnings)
        else ""
    )
    body, quoted = with_citation(excerpt.text, citation, section=section is not None)
    shown = room.show(body)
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
        lines = [_whole_read_line(doc, section, total, copy, why, query, room.grow(limit))]
    else:
        counted = _excerpt_count(quoted, chosen, total)
        searched = _searched_pages(doc) if section is None else ""
        budget = f" Passage budget {limit:,} characters." if excerpt.budget_limited else ""
        lines = [
            f"Passages for {json.dumps(_bounded(_line(query), 320), ensure_ascii=False)} · "
            f"showing {counted}{scope}{copy}{searched}.{budget}"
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
    if window := _window_note(doc, excerpt):
        lines.append(window)
    text = shown.text if whole or record else _with_label_values(shown.text, doc, query, limits)
    lines.extend(_quoted_passage(text, chosen.outside_gaps))
    if (
        section is None
        and record is None
        and not base_offset(doc)
        and (outside := outside_lines(doc, query, limits.ceiling - len(text)))
    ):
        lines.extend(["", LABEL, *_quoted_passage(room.show(outside).text, ("", ""))[1:]])
    if chosen.earlier:
        lines.append(_bounded("Repeated passages already shown in: " + ", ".join(chosen.earlier)))
    if excerpt.more or excerpt.more_sections:
        choices = _section_choices(
            excerpt.more, excerpt.more_sections, partial=excerpt.budget_limited
        )
        lines.extend(_record_content(choices, record))
    lines.extend(
        _read_on(doc, chosen, limits, section, whole=whole, omitted=_omitted(chosen, scope))
    )
    return lines, shown


def _with_label_values(text: str, doc: Document, query: str, limits: PassageLimits) -> str:
    """The passages, then each value that stands on the line under a label the question names."""
    for pair in values_under_labels(doc.markdown, query, text):
        if len(text) + len(pair) + 2 <= limits.ceiling:
            text += f"\n\n{pair}"
    return text


def _read_on(
    doc: Document,
    chosen: Selection,
    limits: PassageLimits,
    section: str | None,
    *,
    whole: bool,
    omitted: bool,
) -> list[str]:
    excerpt = chosen.excerpt
    combined = (
        limits.use_defaults
        and not section
        and not whole
        and omitted
        and excerpt.matched
        and chosen.visible
        and not sizing()
        and command() == "scrape"
        and doc.meta.get(PDF_SEARCH) != "true"
    )
    if combined:
        offset = _passage_offset(doc, chosen.visible[0])
        return [_passage_footer(excerpt, offset=offset)]
    lines = [] if whole else _passage_continuation(doc, chosen)
    if sizing() or (not whole and omitted):
        lines.append(_passage_footer(excerpt))
    return lines


def _passage_offset(doc: Document, block: Block) -> int:
    markdown = doc.markdown
    # Row projections and link labels can differ from the line in the original page.
    anchor = block.read_anchor or block.linked_text or block.text
    if not anchor:
        # A heading with no body is emitted when the next heading starts (or at EOF).
        offset = markdown[: block.start].rstrip().rfind("\n") + 1
    else:
        offset = markdown.find(anchor, block.start)
        offset = offset if offset >= 0 else max(0, markdown.find(anchor))
    # A read from an offset numbers its text from the page's start.
    return max(0, offset + base_offset(doc))


def _passage_continuation(doc: Document, chosen: Selection) -> list[str]:
    if sizing() or command() != "scrape":
        return []
    excerpt = chosen.excerpt
    if excerpt.next_offset is not None:
        offset = excerpt.next_offset + base_offset(doc)
        if step := next_read(offset=offset, without_query=True):
            return ["Next: " + step]
        return [f"Read on with {arg('offset', offset)} and omit {arg('query')}."]
    if not excerpt.matched or not chosen.visible:
        return []
    offset = _passage_offset(doc, chosen.visible[0])
    pointer = arg("offset", offset)
    if doc.meta.get(PDF_SEARCH) == "true":
        # The page marker itself can be the first shown block, including on an OCR page.
        first = doc.meta.get("pdf_first_page", "1")
        for marker in re.finditer(r"^<!-- page (\d+)(?: \(OCR\))? -->$", doc.markdown, re.M):
            if marker.start() > offset - base_offset(doc):
                break
            first = marker[1]
        if (
            not excerpt.more
            and first.isdecimal()
            and (step := next_read(first_page=int(first), without_query=True))
        ):
            return ["Next: " + step]
        pointer = arg("first_page", first)
    return [
        f"In context: {pointer} without {arg('query')}."
        if excerpt.more
        else f"Read in context with {pointer} and omit {arg('query')}."
    ]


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
