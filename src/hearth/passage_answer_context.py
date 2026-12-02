"""Context attached to an answer by its source: named options, examples and numbered tables."""

import re
from collections.abc import Iterator, Sequence
from dataclasses import replace
from itertools import pairwise

from hearth.engine.content import word_count
from hearth.passage_blocks import Block, is_list_item
from hearth.passage_question_words import content_query
from hearth.passage_sentences import prose_breaks
from hearth.search.words import tokens

_INLINE = re.compile(r"`([^`\n]+)`")
_TABLE = re.compile(r"\btable\s+\d+[a-z]?\b", re.I)
_EXAMPLE = re.compile(r"^(?:for example\b|example(?:\s|:))", re.I)


def inline_explanation(block: Block, query: str) -> Block:
    """In a long paragraph contrasting options, start where the named option is the subject."""
    if block.kind != "prose" or len(block.text) < 600 or "`" not in block.text:
        return block
    terms = {
        name
        for name in _INLINE.findall(block.text)
        if " " in name and re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", query, re.I)
    }
    if len(terms) != 1:
        return block
    literal = "`" + next(iter(terms)) + "`"
    starts = [
        0,
        *(end for _, end, sentence in prose_breaks(block.text) if sentence),
        len(block.text),
    ]
    for i, (start, end) in enumerate(pairwise(starts)):
        sentence = block.text[start:end]
        if not 0 <= sentence.find(literal) <= 16:
            continue
        stop = (
            starts[i + 2]
            if i + 2 < len(starts) and "`" not in block.text[end : starts[i + 2]]
            else end
        )
        text = block.text[start:stop].rstrip()
        # A second part ("retry limit") may be answered further down this paragraph.
        # The enclosing heading already identifies its subject and code scope.
        qualifiers = set(tokens(" ".join(w for w in content_query(query).split() if w.islower())))
        context = text + " " + " ".join(h.title for h in block.path)
        if qualifiers.intersection(tokens(block.text)).difference(tokens(context)):
            return block
        offset = word_count(block.text[:start])
        return replace(
            block,
            text=text,
            start=block.start + start,
            words=word_count(text),
            word_start=block.word_start + offset,
            source_word=block.source_word + offset,
        )
    return block


def _table_rows(page: Sequence[Block], i: int, reference: str) -> Iterator[int]:
    """A nearby caption identifies the numeric rows even when a PDF lost their grid."""
    for j in range(max(0, i - 16), min(i + 17, len(page))):
        caption = page[j]
        if caption.path != page[i].path or not re.match(
            re.escape(reference) + r"\b", caption.text, re.I
        ):
            continue
        if j and page[j - 1].kind == "table" and page[j - 1].path == caption.path:
            yield j - 1
            yield j
            return
        start = j
        while start and j - start < 6:
            row = page[start - 1]
            if (
                row.path != caption.path
                or row.text.startswith("<!--")
                or not re.search(r"\d", row.text)
                or len(row.text) > 400
                or row.text.endswith(".")
            ):
                break
            start -= 1
        if start < j and sum(c.isdigit() for b in page[start:j] for c in b.text) >= 5:
            yield from range(start, j + 1)
            return


def context_for(page: Sequence[Block], i: int) -> Iterator[int]:
    block = page[i]
    for ref in _TABLE.finditer(block.text):
        if ref.start() and " ".join(block.text[: ref.start()].lower().split()[-2:]).endswith(
            ("see", "in", "shown in")
        ):
            yield from _table_rows(page, i, ref[0])
    if i + 1 >= len(page) or page[i + 1].path != block.path:
        return
    following = page[i + 1]
    # A short demonstrative or a breakdown of the preceding numerical comparison
    # supplies its interpretation. Keep the adjacent lines under their own heading.
    if block.kind == following.kind == "prose" and (
        (re.match(r"(?:This|These|That|Those)\b", following.text) and len(following.text) <= 220)
        or (
            block.text.count("%") >= 2
            and following.text.count("%") >= 2
            and " vs. " in following.text
        )
    ):
        yield i + 1
        return
    if (
        is_list_item(block.text)
        and following.text.startswith("  ")
        and not is_list_item(following.text)
    ):
        yield i + 1
    elif (
        _EXAMPLE.match(following.text)
        and following.text.rstrip().endswith(":")
        and i + 2 < len(page)
        and page[i + 2].kind == "code"
        and page[i + 2].path == block.path
    ):
        yield i + 1
        yield i + 2
