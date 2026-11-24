"""Identify which words of an authored paragraph have already appeared in this reply."""

import re
from collections.abc import Iterator
from dataclasses import dataclass, replace
from itertools import pairwise

from hearth.passage_blocks import Block


@dataclass(frozen=True, slots=True)
class Span:
    first: int
    end: int
    url: str


type History = dict[str, tuple[Span, ...]]


def _source(block: Block) -> str:
    return block.source or "\n".join(h.line for h in block.path)


def remember(history: History, visible: tuple[Block, ...], url: str) -> None:
    """Called only for a displayed document. Tuple values allow cheap trial renders."""
    for b in visible:
        key = _source(b)
        # A fenced excerpt is indivisible. Its deduplication span covers both fence
        # lines even if one or both were reopened for display.
        words = len(b.text.split()) if b.kind == "code" else b.words
        span = Span(b.source_word, b.source_word + max(1, words), url)
        spans = history.get(key, ())
        if span not in spans:
            history[key] = (*spans, span)
        # A piece of a long paragraph can also occur elsewhere as a standalone paragraph.
        if b.kind == "prose" and b.text and (piece := " ".join(b.text.split())) != key:
            history.setdefault(piece, (Span(0, b.words, url),))


def _overlaps(block: Block, spans: tuple[Span, ...]) -> Iterator[tuple[Block, str | None]]:
    """Different budgets can divide the same prose at different words. Keep the unseen tail."""
    first = block.source_word
    end = first + max(1, block.words)
    spans = tuple(s for s in spans if s.first < end and s.end > first)
    if not spans:
        yield block, None
        return
    for span in spans:
        if span.first <= first and span.end >= end:
            yield block, span.url
            return
    # Code and tables are stored as whole spans. Only prose has internal word cuts.
    words = list(re.finditer(r"\S+", block.text))
    cuts = sorted({first, end, *(p for s in spans for p in (s.first, s.end) if first < p < end)})
    for lo, hi in pairwise(cuts):
        start, stop = words[lo - first].start(), words[hi - first - 1].end()
        owner = next((s.url for s in spans if s.first <= lo < s.end), None)
        yield (
            replace(
                block,
                text=block.text[start:stop],
                start=block.start + start,
                words=hi - lo,
                word_start=block.word_start + lo - first,
                source_word=lo,
            ),
            owner,
        )


def previously_shown(
    page: tuple[Block, ...], history: History | None
) -> tuple[tuple[Block, ...], dict[int, str]]:
    if not history:
        return page, {}
    parts: list[Block] = []
    copies: dict[int, str] = {}
    for block in page:
        for piece, owner in _overlaps(block, history.get(_source(block), ())):
            if owner:
                copies[len(parts)] = owner
            parts.append(piece)
    return tuple(parts), copies
