"""Recognize a section by the words that distinguish it from its peers on this page."""

import re
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass

from hearth.passage_blocks import Block, Heading
from hearth.passage_budget import opening
from hearth.passage_definitions import definitions
from hearth.passage_literal import text_read
from hearth.passage_ranking import competing_passages
from hearth.search.words import STOP

_WORD = re.compile(r"\d+(?:\.\d+)+|[^\W\d][\w]*(?:[.+-][\w]+)*|\d+", re.UNICODE)
_NUMBERING = re.compile(r"^\s*\d+(?:\.\d+)*[.)]\s*")
_ITEM = re.compile(r"^( *)(?:[-+*]|\d+[.)])\s+#{1,6}\s+(.+)$")
_CODE_NAME = re.compile(r"[a-z][A-Z]|\w_\w")
_VERSION = r"v?\d+(?:\.\d+)+"
_FROM_VERSION = re.compile(rf"\bfrom\s+(?:version\s+)?{_VERSION}\b", re.I)
_API_FIELDS = {
    "argument",
    "arguments",
    "exceptions",
    "parameter",
    "parameters",
    "return",
    "returns",
    "signature",
    "throws",
    "type",
}
_STOP = STOP | {"does", "which", "show", "find", "give"}


@dataclass(frozen=True, slots=True)
class _Section:
    title: str
    start: int
    end: int
    item: bool = False


def _words(text: str) -> set[str]:
    return set(_WORD.findall(text_read(text).replace(r"\_", "_").casefold())) - _STOP


def _sections(page: tuple[Block, ...]) -> Iterator[_Section]:
    bounds: dict[Heading, tuple[int, int]] = {}
    for i, block in enumerate(page):
        for h in block.path:
            if not h.table and not h.caption:
                start, _ = bounds.get(h, (i, i))
                bounds[h] = start, i + 1
    for h, (start, end) in bounds.items():
        if end - start < len(page):  # the page title identifies no passage within it
            yield _Section(h.title, start, end)

    # A documentation list can contain a Markdown heading on each bullet. Its fields
    # are indented beneath it and end at the next sibling or the enclosing section.
    for i, block in enumerate(page):
        if block.kind != "prose" or not (m := _ITEM.fullmatch(block.text)):
            continue
        end = i + 1
        while end < len(page) and page[end].path == block.path:
            text = page[end].text
            if len(text) - len(text.lstrip(" ")) <= len(m[1]):
                break
            end += 1
        if end > i + 1:
            yield _Section(m[2], i, end, item=True)
    for label, start, end in definitions(page):
        yield _Section(label, start, end, item=page[start].text.strip().startswith("**`"))


def _distinctive(
    page: tuple[Block, ...], sections: list[_Section], titles: list[set[str]], asked: set[str]
) -> set[str]:
    # Count a word once per local section, including its heading. Only sections with a
    # query word can distinguish one of its terms from the others (e.g. "methods").
    scopes: dict[_Section, set[str]] = defaultdict(set)
    hits = [t & asked for t in titles]
    for s, title in zip(sections, hits, strict=True):
        scopes[s].update(title)
    # Direct text votes for its closest section, never once for every ancestor.
    owners = sorted(sections, key=lambda s: (s.start, -s.end))
    pending = iter(owners)
    following = next(pending, None)
    stack: list[_Section] = []
    for i, b in enumerate(page):
        while stack and stack[-1].end <= i:
            stack.pop()
        while following and following.start == i:
            stack.append(following)
            following = next(pending, None)
        if stack:
            scopes[stack[-1]].update(asked & _words(b.text))
    counts = Counter(w for terms in scopes.values() for w in terms)
    rarest = min(counts.values(), default=0)
    # A word in the title over the entire page cannot distinguish a subsection.
    shared = set(page[0].path).intersection(page[-1].path)
    general = {w for h in shared for w in _words(h.title)}
    return {w for w, n in counts.items() if n * 2 <= len(sections) and n <= 2 * rarest} - general


def named_section(
    page: tuple[Block, ...], query: str, limit: int, *, exact: bool = False
) -> tuple[Block, ...]:
    """The uniquely best named subtree, with nested entries, in their original order."""
    asked = _words(query)
    sections = list(_sections(page))
    titles = [_words(_NUMBERING.sub("", s.title)) for s in sections]
    hits = [t & asked for t in titles]
    if not any(hits) or (exact and asked not in titles):
        return ()
    distinctive = _distinctive(page, sections, titles, asked)
    if not distinctive:
        return ()
    scored = []
    for s, title, found in zip(sections, titles, hits, strict=True):
        rare = distinctive & found
        if not rare or (exact and title != asked):
            continue
        # A fully named multi-word title can also identify the target when the question
        # gives extra context, such as the version one is upgrading from. A complete
        # code identifier is a name even when the question also asks for its fields.
        code = bool(title <= asked and (s.item or _CODE_NAME.search(s.title)))
        complete = bool(title <= asked and len(title) >= 2)
        if not (distinctive <= found or code or (complete and len(rare) >= 2)):
            continue
        scored.append(((code, len(rare), title <= asked, len(found), -len(title)), s))
    if not scored:
        return ()
    best = max(score for score, _ in scored)
    winners = [s for score, s in scored if score == best]
    if len(winners) != 1:
        return ()
    section = winners[0]
    group = page[section.start : section.end]
    title = _words(_NUMBERING.sub("", section.title))
    if title == asked or (best[0] and asked - title <= _API_FIELDS):
        # A signature request names fields of this item. An index can echo all of them.
        return group
    # When the full title names a release, the version being upgraded from is context.
    if title <= asked and any(re.fullmatch(_VERSION, w) for w in title):
        query = _FROM_VERSION.sub("", query)
    # A question can mention an option while asking how to do something elsewhere.
    # Only the words in the opening that fits can support choosing it over that prose.
    return () if competing_passages(page, opening(group, limit), query, limit) else group
