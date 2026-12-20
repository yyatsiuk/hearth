"""An event or listing page answers with each item's name and its time, place and price.

Pike Place Market's event page lists activities as headings, each opened by a short line
with its time and place ("11am - 4pm (Line Closes 3pm) | Under the Public Market Center
sign") and then a description. A question about times, prices or "free" came back as one
calendar link, "17 of 730 words" (2026-11-26), and with this round's ranking as the whole
11,735-character page. The answer is each item's heading with that opening line, any line
that says "free" or a price, and the page's own date heading.
"""

import re
from collections.abc import Sequence
from dataclasses import replace

from hearth.answers.passages.blocks import Block, Heading, assemble
from hearth.engine.content import word_count

_ASKED = re.compile(
    r"\b(?:times?|when|dates?|prices?|costs?|free|admission|tickets?|locations?|where|"
    r"venues?|hours)\b",
    re.I,
)
_DATE = re.compile(
    r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.? \d{1,2}\b", re.I
)
_PRICED = re.compile(r"\bfree\b|\$\d", re.I)
_TIMED = re.compile(r"\b\d{1,2}(?::\d{2})?\s*(?:am|pm|a\.m\.|p\.m\.)|\bfree\b|\$\d", re.I)
_BOLD = re.compile(r"\*\*[^*\n]+\*\*")
_MIN_ITEMS = 3
_FACTS_CHARS = 160


def _facts(block: Block) -> str:
    """The item's opening line, and any short line of it that says free or a price."""
    lines = [line.strip() for line in block.text.splitlines() if line.strip()]
    if not lines or len(lines[0]) > _FACTS_CHARS:
        return ""
    # An item's facts line is set apart (bold) or states a time, a price or "free"; the
    # first line of an ordinary section is not one.
    if not (_BOLD.fullmatch(lines[0]) or _TIMED.search(lines[0])):
        return ""
    priced = [line for line in lines[1:] if _PRICED.search(line) and len(line) <= _FACTS_CHARS]
    return "\n".join((lines[0], *priced))


def _items(page: Sequence[Block]) -> list[tuple[int, Block]]:
    """The first block under each of a run of sibling headings, as a compact item."""
    runs: dict[tuple[Heading, ...], list[tuple[int, Block]]] = {}
    for i, block in enumerate(page):
        if not block.path or block.kind != "prose" or (i and page[i - 1].path == block.path):
            continue
        if facts := _facts(block):
            # The description left out is part of the item, not words skipped between items.
            item = replace(
                block,
                text=facts,
                words=word_count(facts),
                source_end_word=block.word_start + block.words,
            )
            runs.setdefault(block.path[:-1], []).append((i, item))
    found = max(runs.values(), key=len, default=[])
    timed = sum(bool(_TIMED.search(block.text)) for _, block in found)
    return found if len(found) >= _MIN_ITEMS and 3 * timed >= len(found) else []


def listing_items(page: tuple[Block, ...], query: str, limit: int) -> tuple[Block, ...]:
    if not _ASKED.search(query):
        return ()
    items = _items(page)
    if not items:
        return ()
    first = items[0][0]
    # The page's own date, written as a heading over no text ("Saturday, November 28").
    dated = next(
        (b for b in page[:first] if not b.text and b.path and _DATE.search(b.path[-1].title)),
        None,
    )
    chosen = tuple(block for _, block in items)
    if dated:
        # The date is context for each activity, never a separate empty passage.
        chosen = tuple(
            replace(b, path=(*dated.path, *(h for h in b.path if h not in dated.path)))
            for b in chosen
        )
    while chosen and len(assemble(chosen)[0]) > limit:
        chosen = chosen[:-1]
    return chosen if len(chosen) >= _MIN_ITEMS else ()
