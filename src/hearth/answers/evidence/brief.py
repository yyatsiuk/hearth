"""What a `search` reply leaves out of the passages chosen for it: text that says nothing new.

The packer fills its room, so a long reply repeats one fact from page after page. A part stays
when it is about the question and adds something the parts before it did not show: a name, a
number, or mostly new words. A word of the page's own title tells its parts nothing apart ("opera"
on a page about the opera house), so another asked word is needed when the question has one.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace

from hearth.answers.evidence.pack_views import View, _order
from hearth.answers.evidence.sources import Source
from hearth.answers.passages.blocks import Block, is_list_item
from hearth.answers.passages.ranking import lexical_matcher
from hearth.engine.content import word_count
from hearth.text.words import tokens

# Prose longer than this is cut to the sentences that count.
_LONG = 200
# A result's snippet. At 120 characters recorded replies lost 3% of their key facts, at 200 none
# (2026-12-22).
SNIPPET_CHARS = 200
_NUMBER_OR_WORD = re.compile(r"\b(?:\d[\d,.:]*\d|\d|[^\W\d_][\w'-]{2,})\b")
_SENTENCE_END = re.compile(r"(?<=[.!?…])\s+|(?<=[。\uff01\uff1f])\s*")
_ENDED = re.compile(r"""[.!?…。\uff01\uff1f:;|]["'\u2019\u201d)\]*_]*(?:\[\d+\])*\s*$""")


def _named(text: str) -> set[str]:
    """Numbers and names: a word that starts with a capital, or of a script without case."""
    return {w for w in _NUMBER_OR_WORD.findall(text) if not w[0].islower()}


@dataclass
class _Shown:
    """The names, numbers and words the reply shows so far."""

    names: set[str] = field(default_factory=set)
    words: set[str] = field(default_factory=set)

    def add(self, text: str) -> None:
        self.names |= _named(text)
        self.words |= set(tokens(text))

    def names_new(self, text: str) -> bool:
        return bool(_named(text) - self.names)

    def mostly_new(self, text: str) -> bool:
        words = set(tokens(text))
        return 2 * len(words - self.words) >= len(words) > 0


class _About:
    """Whether a part of one page is about the question, beyond the page's own subject."""

    def __init__(self, question: str, title: str) -> None:
        self._match = lexical_matcher(question)
        self._asked = self._match(question).terms
        self._own = self._asked - self._match(title).terms

    def terms(self, text: str) -> int:
        """How many asked words it holds; none when all are the page's subject."""
        found = self._match(text).terms & self._asked
        return len(found) if found and (not self._own or found & self._own) else 0


def _counts(text: str, path: str, about: _About, shown: _Shown) -> bool:
    asked = about.terms(f"{path}\n{text}")
    # An explanation may hold no name or number: two asked words and mostly new ones do.
    return bool(asked) and (shown.names_new(text) or (asked > 1 and shown.mostly_new(text)))


def _cut(block: Block, path: str, about: _About, shown: _Shown) -> Block | None:
    """The block, or of long prose the run of sentences from the first that counts to the last."""
    if block.kind != "prose" or len(block.text) <= _LONG:
        return block if _counts(block.text, path, about, shown) else None
    starts = [0, *(m.end() for m in _SENTENCE_END.finditer(block.text))]
    spans = [(a, b) for a, b in zip(starts, [*starts[1:], len(block.text)], strict=True) if a < b]
    kept = [span for span in spans if _counts(block.text[slice(*span)], path, about, shown)]
    if not kept:
        return None
    first, last = kept[0][0], kept[-1][1]
    text = block.text[first:last].rstrip()
    if first == 0 and last == len(block.text):
        return block
    text = ("… " if first else "") + text + (" …" if last < len(block.text) else "")
    return replace(block, text=text, words=word_count(text))


def _continues(previous: Block | None, block: Block) -> bool:
    """The next piece of a paragraph that was split inside a sentence: a value may stand there."""
    return (
        previous is not None
        and previous.kind == block.kind == "prose"
        and bool(block.source)
        and previous.source == block.source
        and not _ENDED.search(previous.text)
    )


def _introduces(block: Block) -> bool:
    return block.kind == "prose" and block.text.rstrip("*_ ").endswith(":")


def _page(view: View, about: _About, shown: _Shown) -> tuple[Block, ...]:
    """The parts that count. An item of a list is about what the line above the list says, and
    brings that line."""
    kept: list[Block] = []
    before: Block | None = None  # the piece just before, when it is kept to its end
    intro: Block | None = None
    for block in view.pieces:
        if not is_list_item(block.text):
            intro = block if _introduces(block) else None
        context = "\n".join((*(h.line for h in block.path), intro.text if intro else ""))
        part = block if _continues(before, block) else _cut(block, context, about, shown)
        before = block if part is not None and part.text.endswith(block.text[-20:]) else None
        if part is None:
            continue
        if intro is not None and intro not in kept and intro is not block:
            kept.append(intro)
        kept.append(part)
        shown.add(part.text)
    return tuple(kept)


def brief(items: Sequence[Source], views: Mapping[int, View], question: str) -> dict[int, View]:
    """The page passages worth their room, in the order they are shown; a snippet is not one.

    Rows of a data file stay whole. When no page has a part that counts,
    the passages stay as they were chosen: the words asked for may be written another way.
    """
    shown = _Shown()
    kept: dict[int, View] = {}
    for i in _order(dict(views), items):
        view = views[i]
        if not view.pieces:
            continue
        if items[i].lookup:
            kept[i] = view
            shown.add(view.page[0])
            continue
        pieces = _page(view, _About(question, items[i].title), shown)
        if pieces or view.kept:
            shown.add(view.kept)
            # The mark after a list cut short stands behind the list's last shown item.
            end = view.list_end if pieces[-1:] == view.pieces[-1:] else 0
            kept[i] = replace(view, pieces=pieces, snippet="", also=frozenset(), list_end=end)
    if any(view.pieces for view in kept.values()):
        return kept
    return {i: view for i, view in views.items() if view.pieces}


class Snippets:
    """Search excerpts cut to what the reply does not say yet, one after another."""

    def __init__(self, text: str) -> None:
        self._shown = _Shown()
        self._shown.add(text)

    def cut(self, snippet: str) -> str:
        parts = []
        for part in filter(None, _SENTENCE_END.split(snippet)):
            if self._shown.names_new(part) or self._shown.mostly_new(part):
                parts.append(part)
                self._shown.add(part)
        text = " ".join(parts)
        if len(text) <= SNIPPET_CHARS:
            return text
        head, space, _ = text[:SNIPPET_CHARS].rpartition(" ")
        return (head if space else text[:SNIPPET_CHARS]) + " …"
