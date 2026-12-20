"""Identify which words of an authored paragraph have already appeared in this reply."""

import re
from collections.abc import Iterator
from dataclasses import dataclass, replace
from itertools import groupby, islice, pairwise

from hearth.answers.passages.blocks import Block
from hearth.engine.content import has_cjk, token_count, word_count


@dataclass(frozen=True, slots=True)
class Span:
    first: int
    end: int
    url: str


type History = dict[str, tuple[Span, ...]]

_SHORT_LINE_WORDS = 5


def _source(block: Block) -> str:
    return block.source or "\n".join(h.line for h in block.path)


def remember(history: History, visible: tuple[Block, ...], url: str) -> None:
    """Called only for a displayed document. Tuple values allow cheap trial renders."""
    for b in visible:
        key = _source(b)
        # A fenced excerpt is indivisible. Its deduplication span covers both fence
        # lines even if one or both were reopened for display.
        words = word_count(b.text) if b.kind == "code" else b.words
        if b.linked_text:
            words = word_count(b.linked_text)
        span = Span(b.source_word, b.source_word + max(1, words), url)
        spans = history.get(key, ())
        if span not in spans:
            history[key] = (*spans, span)
        # A piece of a long paragraph can also occur elsewhere as a standalone paragraph.
        if b.kind == "prose" and b.text and (piece := " ".join(b.text.split())) != key:
            history.setdefault(piece, (Span(0, b.words, url),))


def _word_spans(text: str) -> Iterator[tuple[int, int]]:
    """Use the same word units as Block.words when slicing a previously shown span."""
    for token in re.finditer(r"\S+", text):
        if not has_cjk(token[0]):
            if _has_content(token[0]):
                yield token.span()
            continue
        at = token.start()
        for individual, chars in groupby(token[0], has_cjk):
            piece = "".join(chars)
            end = at + len(piece)
            if individual:
                yield from ((i, i + 1) for i in range(at, end))
            elif _has_content(piece):
                yield at, end
            at = end


def _has_content(text: str) -> bool:
    # Rules, pipes and bullets are no words (engine/content.py::content_units).
    return any(char.isalnum() for char in text)


def _overlaps(block: Block, spans: tuple[Span, ...]) -> Iterator[tuple[Block, str | None]]:
    """Different budgets can divide the same prose at different words. Keep the unseen tail."""
    first = block.source_word
    end = first + max(1, word_count(block.linked_text) if block.linked_text else block.words)
    spans = tuple(s for s in spans if s.first < end and s.end > first)
    if not spans:
        yield block, None
        return
    for span in spans:
        if span.first <= first and span.end >= end:
            yield block, span.url
            return
    # Code and tables are stored as whole spans. Only prose has internal word cuts.
    if block.linked_text:
        block = replace(block, text=block.linked_text, linked_text="", source_end_word=None)
    words = _word_spans(block.text)
    cuts = sorted({first, end, *(p for s in spans for p in (s.first, s.end) if first < p < end)})
    for lo, hi in pairwise(cuts):
        start, stop = next(words)
        if hi - lo > 1:
            _, stop = next(islice(words, hi - lo - 2, None))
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
        source = _source(block)
        line = source.strip()
        if (
            token_count(line) <= _SHORT_LINE_WORDS
            and "\n" not in line
            and not line.endswith((".", "!", "?", "。", "\uff01", "\uff1f"))
        ):
            # A short label or value repeated on the next page is that page's own:
            # airnow.gov Salt Lake City lost "Pollutant: PM2.5" because Fresno had shown
            # it, and flightaware.com UAL1 showed nothing after DAL1 (2026-11-26).
            parts.append(block)
            continue
        for piece, owner in _overlaps(block, history.get(source, ())):
            if owner:
                copies[len(parts)] = owner
            parts.append(piece)
    return tuple(parts), copies
