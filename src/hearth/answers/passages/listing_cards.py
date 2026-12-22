"""Return the cards of a listing grid that match a question, as compact records."""

import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, replace

from hearth.answers.passages.blocks import Block, Heading, assemble, is_list_item, without_captions
from hearth.answers.passages.field_values import asked_values, satisfied, stated
from hearth.engine.content import word_count
from hearth.reply_memo import per_reply_by_identity

type Words = Callable[[str], tuple[str, ...]]

_ITEM = re.compile(r"^ {0,3}(?:[-+*]|\d{1,9}[.)])[ \t]+")
_LINK = re.compile(r"\[([^\[\]\n]*)\]\([^\s)]*\)")
_EMPTY_LINK = re.compile(r"\[\s*\]\([^\s)]*\)")
_CHECKBOX = re.compile(r"\[[ xX]\] (.+)")
_LINK_TARGET = re.compile(r"\]\([^\s)]*\)")
_DOT = re.compile(r"\d{1,2}\.")
_COUNTER = re.compile(r"\d{1,3} of \d{1,3}")
_WORDS = re.compile(r"[^\W_]+")
_HEADING = re.compile(r"^#{1,6}\s+")
_DIGIT = re.compile(r"\d")
_FIELD_CHARS = 160
_MAX_FIELDS = 12
_MIN_CARDS = 3


@dataclass(frozen=True, slots=True)
class _Card:
    item: Block
    marker: str
    title: str
    fields: tuple[str, ...]  # One short line each, captions removed, whitespace collapsed.


def _lines(text: str) -> Iterator[str]:
    # A link label can span lines and blocks ("[Rating 4.8 ...\n\n4.8 (196 reviews)](...)").
    pending: list[str] = []
    for line in text.splitlines():
        pending.append(line)
        joined = " ".join(pending)
        if joined.count("[") <= joined.count("]"):
            yield joined
            pending = []
    if pending:
        yield " ".join(pending)


def _shown(field: str) -> str:
    # The title carries the card's link; a link inside an attribute line keeps its label.
    return _LINK.sub(r"\1", field)


def _clean(text: str) -> str:
    return " ".join(_EMPTY_LINK.sub("", without_captions(text)).split())


def _filler(text: str) -> bool:
    """Image captions, carousel dots and "1 of 6" counters say nothing about a card."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if lines and all(_DOT.fullmatch(line) or _COUNTER.fullmatch(line) for line in lines):
        return True
    return not _WORDS.search(_LINK_TARGET.sub("]", without_captions(text)))


def _titled(title: str) -> bool:
    # A card opens with the link to its own page. A list item that is mostly prose with a
    # reference link in it (a changelog entry) is not a card.
    labels = len(_WORDS.findall(" ".join(match[1] for match in _LINK.finditer(title))))
    return labels > 0 and labels >= len(_WORDS.findall(_LINK.sub(" ", title)))


def _continues(block: Block, item: Block, indent: int) -> bool:
    # A paragraph split for size keeps going even though its later pieces lost the indent.
    return (
        block.kind == "prose"
        and block.path == item.path
        and (block.text.startswith(" " * indent) or block.source_word > 0)
    )


def _fields(
    page: Sequence[Block], item: Block, start: int, indent: int
) -> tuple[list[str] | None, int]:
    """The card's short lines and the index after its last block; None for a nested list."""
    texts: list[str] = []
    nested = False
    j = start
    while j < len(page) and _continues(page[j], item, indent):
        child = page[j].text.strip()
        # A nested list makes a tree of links (a menu), not a card with attributes.
        nested = nested or is_list_item(child)
        if not _filler(child):
            texts.append(child)
        j += 1
    lines = (_clean(line) for line in _lines("\n".join(texts)) if not _filler(line))
    fields = [f for f in lines if f and len(_shown(f)) <= _FIELD_CHARS]
    return (None if nested else fields), j


def _cards(page: Sequence[Block]) -> Iterator[_Card]:
    i = 0
    while i < len(page):
        item = page[i]
        marker = _ITEM.match(item.text) if item.kind == "prose" else None
        title = _clean(item.text[marker.end() :]) if marker else ""
        if marker is None or (_WORDS.search(title) and not _titled(title)):
            i += 1
            continue
        fields, i = _fields(page, item, i + 1, len(marker[0]))
        if fields is not None and not _WORDS.search(title):
            # A card can open with its photo; the title link is then its first line.
            first = _HEADING.sub("", fields[0]) if fields else ""
            title, fields = (first, fields[1:]) if _titled(first) else ("", fields)
        if fields is not None and title:
            yield _Card(item, marker[0], _HEADING.sub("", title), tuple(fields[:_MAX_FIELDS]))


def _prose_cards(page: Sequence[Block]) -> Iterator[_Card]:
    """Cards written as separate lines: a title link, then short lines up to the next photo.

    Badges above the title ("2h ago", "Verified") follow the photo and are left out.
    """
    i = 0
    while i < len(page):
        item = page[i]
        text = item.text.strip()
        if item.kind != "prose" or is_list_item(text) or not _LINK.fullmatch(text):
            i += 1
            continue
        fields: list[str] = []
        j = i + 1
        while j < len(page) and page[j].path == item.path and len(fields) < _MAX_FIELDS:
            line = page[j].text.strip()
            if page[j].kind != "prose" or "\n" in line or is_list_item(line) or _filler(line):
                break
            if _LINK.fullmatch(line) or len(_shown(line)) > _FIELD_CHARS:
                break
            fields.append(_clean(line))
            j += 1
        title = _clean(text)
        if _titled(title):
            yield _Card(item, "- ", title, tuple(fields))
        i = max(j, i + 1)


def _without_calls_to_action(cards: Sequence[_Card]) -> list[_Card]:
    # A link or checkbox repeated on most cards ("Check Availability", "[ ] Compare") is a
    # control, not an attribute.
    def label(field: str) -> str:
        match = _LINK.fullmatch(field) or _CHECKBOX.fullmatch(field)
        return match[1].casefold() if match else ""

    counts = Counter(name for card in cards for name in {label(f) for f in card.fields} if name)
    buttons = {name for name, count in counts.items() if 2 * count >= len(cards) and count >= 2}
    return [
        replace(card, fields=tuple(f for f in card.fields if label(f) not in buttons))
        for card in cards
    ]


def _grids(page: Sequence[Block], found: Iterable[_Card]) -> Iterator[list[_Card]]:
    groups: dict[tuple[Heading, ...], list[_Card]] = defaultdict(list)
    for card in sorted(found, key=lambda c: c.item.start):
        groups[card.item.path].append(card)
    for group in groups.values():
        # A bare link is a shortcut ("MacBook Air 13\"") above the results, not a card.
        cards = _without_calls_to_action([card for card in group if card.fields])
        detailed = [card for card in cards if len(card.fields) >= 2]
        valued = [card for card in cards if any(map(_DIGIT.search, card.fields))]
        # A grid repeats one shape: several cards, each with short lines such as a
        # price, a measure or a place. Lists of links with one note do not qualify.
        if len(detailed) >= _MIN_CARDS and 2 * len(valued) >= len(cards):
            yield cards


def _render(card: _Card) -> str:
    shown = " · ".join(map(_shown, card.fields))
    values = f"\n{' ' * len(card.marker)}{shown}" if shown else ""
    return card.marker + card.title + values


def _named(card: _Card, query: frozenset[str], words: Words) -> frozenset[str]:
    # The title must name the item asked about. An issue timeline is a list of linked
    # user names whose lines mention the question (GitHub issues in the passage set).
    if not query.intersection(words(card.title)):
        return frozenset()
    return query.intersection(words(" ".join((card.title, *card.fields))))


def _record(cards: Sequence[_Card], omitted: int) -> Block:
    text = "\n".join(map(_render, cards))
    first = cards[0].item
    return replace(first, text=text, source=text, words=word_count(text), omitted_records=omitted)


def _top(named: Sequence[tuple[_Card, frozenset[str]]]) -> list[_Card]:
    """The cards whose matched terms no other card's terms strictly contain."""
    sets = {terms for _, terms in named if terms}
    top = {terms for terms in sets if not any(terms < other for other in sets)}
    return [card for card, terms in named if terms in top]


def _fields_named(
    card: _Card, query: frozenset[str], words: Words, values: dict[str, int]
) -> frozenset[str]:
    # A bare number is bound to its field ("2 bedroom"); "1-2 baths" does not answer it.
    text = " ".join(card.fields)
    named = query.intersection(words(text)) | (stated(text) & query)
    named = frozenset(w for w in named if not w.isdecimal())
    return named | {label for label, value in values.items() if satisfied(text, label, value)}


def _by_fields(
    cards: Sequence[_Card], query: frozenset[str], words: Words, raw: str
) -> list[_Card]:
    """Cards matched by the fields the question names: price, beds, area, address."""
    values = asked_values(raw)
    named = [(card, _fields_named(card, query, words, values)) for card in cards]
    # Two values most cards state ("$3,739", "2 beds", "1200 Zed St") make the grid the
    # answer. Words alone do not: forum posts and issue timelines also open with a link.
    states = [stated(" ".join(card.fields)) | values.keys() for card in cards]
    common = {
        w
        for w in (query | values.keys())
        if 2 * sum(w in t and w in v for (_, t), v in zip(named, states, strict=True)) >= len(named)
    }
    return _top(named) if len(common) >= 2 else []


@per_reply_by_identity
def _all_cards(page: tuple[Block, ...]) -> tuple[tuple[_Card, ...], tuple[_Card, ...]]:
    """The cards a page lists, and those it writes as lines."""
    return tuple(_cards(page)), tuple(_prose_cards(page))


def listing_cards(
    page: Sequence[Block], query: frozenset[str], words: Words, limit: int, raw: str = ""
) -> tuple[Block, ...]:
    """Cards naming the most question words, in page order, without captions or carousel dots."""
    best: tuple[int, list[_Card]] = (0, [])
    listed, written = _all_cards(tuple(page))
    for cards in _grids(page, listed):
        matching = _top([(card, _named(card, query, words)) for card in cards])
        # The titles must name the question's subject. One shared word is incidental: a
        # timeline entry by "kubernetes-prow" on a Kubernetes issue is not a listing.
        titled = max((len(query.intersection(words(c.title))) for c in matching), default=0)
        if titled > best[0] and (titled >= 2 or 2 * titled >= len(query)):
            best = (titled, matching)
    # Cards written as lines are only read by their fields; a grid split by section
    # headings ("Sweet deals near ...") is one grid of results.
    fielded = [
        card
        for cards in _grids(page, (*listed, *written))
        if _by_fields(cards, query, words, raw)
        for card in cards
    ]
    matching = best[1] or (_by_fields(fielded, query, words, raw) if fielded else [])
    if not matching:
        return ()
    shown: list[_Card] = []
    for card in matching:
        if len(assemble((_record([*shown, card], 0),))[0]) > limit:
            break
        shown.append(card)
    return (_record(shown, len(matching) - len(shown)),) if shown else ()
