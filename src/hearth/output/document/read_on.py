"""What follows the passages of a reply: how to read on, and the quoted block itself."""

import re

from hearth.answers.passages.blocks import Block
from hearth.answers.passages.excerpt import Selection
from hearth.answers.passages.label_above import values_under_labels
from hearth.models import Document
from hearth.output.document.from_offset import base_offset
from hearth.output.document.named_page import NamedPage
from hearth.output.document.notes import _passage_footer
from hearth.output.document.opening import LABEL as OPENING_LABEL
from hearth.output.document.outside import LABEL as OUTSIDE_LABEL
from hearth.output.document.outside import all_outside, outside_lines
from hearth.output.link_text import Room, Shortened
from hearth.output.reply_text import _delimiters
from hearth.reading.continuation import next_read
from hearth.reading.focus import PDF_SEARCH
from hearth.tools.caller import arg, command, sizing


def _read_on(
    doc: Document,
    chosen: Selection,
    limits_use_defaults: bool,
    section: str | None,
    *,
    whole: bool,
    omitted: bool,
) -> list[str]:
    excerpt = chosen.excerpt
    combined = (
        limits_use_defaults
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


def _with_label_values(
    text: str, doc: Document, query: str, ceiling: int, opening: str, named: str
) -> str:
    """The passages, then each value that stands on the line under a label the question names."""
    # A bare "Yes" on the named page is not the value of a label on another one.
    there = values_under_labels(named, query, "")
    for pair in values_under_labels(doc.markdown, query, f"{opening}\n\n{text}"):
        if pair not in there and len(text) + len(pair) + 2 <= ceiling:
            text += f"\n\n{pair}" if text else pair
    return text


def _page_quotes(  # noqa: PLR0913, PLR0917 - the read, what was chosen from it and how it is shown
    doc: Document,
    query: str,
    ceiling: int,
    chosen: Selection,
    passages: str,
    opening: str,
    named: NamedPage,
    room: Room,
    *,
    plain: bool,
    as_shown: bool,
    complete: bool,
) -> tuple[list[str], Shortened]:
    """The page's quoted text: its opening, the passages and, for a `plain` read of a whole
    page, the lines from outside the main text: all of them beside a short page that is `complete`.
    Also which short link forms those blocks use, with the opening as shown."""
    start = room.show(opening)
    text = passages
    if not as_shown:
        text = _with_label_values(passages, doc, query, ceiling, opening, named.text)
    page = room.show(named.text)
    lines = _quoted_blocks(start.text, text, chosen.outside_gaps, alone=not named.text)
    if named.text:
        lines.extend(["", named.label, *_quoted_passage(page.text, ("", ""))[1:]])
    left = ceiling - len(text) - len(start.text) - len(named.text)
    outside = ""
    if plain and not base_offset(doc):
        outside = (all_outside(doc, left) if complete else "") or outside_lines(doc, query, left)
    beside = room.show(outside)
    if outside:
        lines.extend(["", OUTSIDE_LABEL, *_quoted_passage(beside.text, ("", ""))[1:]])
    return lines, Shortened(
        start.text,
        start.rooted or page.rooted or beside.rooted,
        start.same_page or page.same_page or beside.same_page,
    )


def _quoted_blocks(opening: str, passages: str, gaps: tuple[str, str], *, alone: bool) -> list[str]:
    """The page's opening under its label, then the passages; neither is printed empty,
    unless the reply would be left with no block (`alone`: no other follows)."""
    lines = ["", OPENING_LABEL, *_quoted_passage(opening, ("", ""))[1:]] if opening else []
    if passages or (alone and not opening):
        lines.extend(_quoted_passage(passages, gaps))
    return lines
