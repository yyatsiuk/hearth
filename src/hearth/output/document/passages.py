"""The reply to a read that carries a query."""

import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, replace

from hearth.answers.passages.blocks import prefix
from hearth.answers.passages.excerpt import Selection
from hearth.answers.passages.history import History, remember
from hearth.answers.passages.own_name import asked_of
from hearth.answers.passages.page_map import MAP_CHARS
from hearth.answers.passages.prose_sections import broad_context
from hearth.answers.passages.ranking import lexical_matcher
from hearth.answers.passages.select import selection
from hearth.engine.adapters.official_view import RecordView
from hearth.engine.content import has_cjk
from hearth.models import Document
from hearth.output.document.from_offset import base_offset
from hearth.output.document.headline import _header, _record_field_lines, _scope
from hearth.output.document.named_page import NONE, NamedPage, beside
from hearth.output.document.notes import (
    _section_choices,
)
from hearth.output.document.opening import (
    WHOLE_REASON,
    after_opening,
    applies,
    opening_end,
    shows_all,
    visible_past,
    whole_page,
)
from hearth.output.document.outside import answers_outside
from hearth.output.document.read_on import _omitted, _page_quotes, _read_on
from hearth.output.link_text import PageLinks, Room, Shortened
from hearth.output.reply_text import _bounded, _delimiters, _line
from hearth.reading.continuation import full_requested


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


def _choose(  # noqa: PLR0913 - the read, its limits and each way the reply is shaped
    doc: Document,
    query: str,
    limits: PassageLimits,
    citation: str,
    names: dict[int, str] | None,
    seen: History | None,
    links: PageLinks | None,
    *,
    opens: bool,
) -> tuple[Selection, int, Room, str, str]:
    """The passages, their budget, the room links leave, the page's opening beside them, and why
    a page that is now whole is whole."""
    opens = opens and not base_offset(doc) and applies(doc)

    def select(chars: int) -> Selection:
        return _cited_selection(
            doc.markdown, query, chars, "", names, seen, use_miss_budget=not limits.use_defaults
        )

    chosen, limit = query_selection(doc.markdown, query, limits, citation, names, seen)
    # A record's citation is charged in shown characters; its pages are not shortened.
    room = Room.for_page(doc.markdown, None if citation else links)
    if opens and (whole := whole_page(doc, chosen)):
        return whole, max(limit, len(doc.markdown)), room, "", WHOLE_REASON
    if room.links and chosen.excerpt.text != doc.markdown:
        chosen, room = _grown(chosen, limit, room, select)
    if not opens:
        return chosen, limit, room, "", ""
    chosen, opening = after_opening(doc.markdown, chosen, limit, room, select)
    return chosen, limit, room, opening, ""


def _cited_links(
    doc: Document, record: RecordView | None, limit: int, links: PageLinks | None
) -> tuple[str, PageLinks | None]:
    """The record's citation, when it leaves room for passages, and the links they quote."""
    citation = record.reference if record else ""
    if len(citation) + 2 >= limit:
        citation = ""
    # Quoted passages drop footnote addresses even where other links stay whole.
    if record is None:
        links = links.quoting() if links else PageLinks.footnotes(doc.url, doc.final_url)
    return citation, links


def _is_whole(doc: Document, quoted: str) -> bool:
    # Reassembled blocks may differ only in whitespace. Equal word counts alone can
    # also describe a clipped excerpt or a fragment received on the daemon wire.
    return not _scope(doc) and (quoted == doc.markdown or quoted.split() == doc.markdown.split())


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
    opens: bool = False,
) -> tuple[list[str], Shortened]:
    """The reply's lines, and which short link forms they use; `opens` adds the page's start."""
    limit = limits.initial
    if section is None and (field_lines := _record_field_lines(doc, query, limit, record)):
        return field_lines, UNCHANGED
    citation, links = _cited_links(doc, record, limit, links)
    # A record's own reader takes its identifiers out of the question or uses them.
    asked = asked_of(doc, query) if record is None else query
    chosen, limit, room, opening, reason = _choose(
        doc,
        asked,
        limits,
        citation,
        names,
        seen,
        links,
        opens=opens and section is None and record is None,
    )
    if seen is not None:
        remember(seen, chosen.visible, _line(doc.url))
    body, quoted = with_citation(chosen.excerpt.text, citation, section=section is not None)
    whole = _is_whole(doc, quoted)
    named = NONE
    if opens and section is None and record is None and not whole and not base_offset(doc):
        named, opening, body = beside(doc.markdown, asked, opening, body, limits.ceiling)
        quoted = body
    shown = room.show(body)
    body_lines, used = _body_lines(
        doc, asked, limits, chosen, shown, opening, named, room, record, section, whole=whole
    )
    lines = _header(
        doc,
        query,
        chosen,
        room.grow(limit) if whole else limit,
        quoted,
        whole=whole,
        section=section,
        opening=f"{opening}\n\n{named.text}",
        why_whole=reason,
        outside=answers_outside(body_lines, doc, asked),
    )
    return lines + body_lines, used


def _body_lines(  # noqa: PLR0913, PLR0917 - the read, what was chosen from it and how it is shown
    doc: Document,
    query: str,
    limits: PassageLimits,
    chosen: Selection,
    shown: Shortened,
    opening: str,
    named: NamedPage,
    room: Room,
    record: RecordView | None,
    section: str | None,
    *,
    whole: bool,
) -> tuple[list[str], Shortened]:
    """The reply's lines from the quoted text on, and which short link forms they use."""
    lines, start = _page_quotes(
        doc,
        query,
        limits.ceiling,
        chosen,
        shown.text,
        opening,
        named,
        room,
        plain=section is None and not record,
        as_shown=whole or record is not None,
        complete=limits.use_defaults and shows_all(doc.markdown, chosen.excerpt.text),
    )
    lines.extend(
        _after_passages(doc, chosen, limits, record, section, whole=whole, opening=opening)
    )
    rooted, same_page = shown.rooted or start.rooted, shown.same_page or start.same_page
    return lines, Shortened(shown.text, rooted, same_page)


def _after_passages(
    doc: Document,
    chosen: Selection,
    limits: PassageLimits,
    record: RecordView | None,
    section: str | None,
    *,
    whole: bool,
    opening: str,
) -> list[str]:
    excerpt = chosen.excerpt
    lines = []
    if chosen.earlier:
        lines.append(_bounded("Repeated passages already shown in: " + ", ".join(chosen.earlier)))
    if excerpt.more or excerpt.more_sections:
        choices = _section_choices(
            excerpt.more, excerpt.more_sections, partial=excerpt.budget_limited
        )
        lines.extend(_record_content(choices, record))
    if opening:
        visible = visible_past(chosen.visible, opening_end(doc.markdown))
        chosen = replace(chosen, visible=visible)
    omitted = _omitted(chosen, _scope(doc))
    lines.extend(_read_on(doc, chosen, limits.use_defaults, section, whole=whole, omitted=omitted))
    return lines
