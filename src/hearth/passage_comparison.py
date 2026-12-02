"""Read the requested detail under each of two explicitly compared sibling entries."""

import re
from collections import Counter
from collections.abc import Callable

from hearth.passage_blocks import Block
from hearth.passage_entries import Entry, headed_ranges, section_families
from hearth.passage_literal import text_read
from hearth.passage_ranking import Hit, _matcher

_DIVIDE = re.compile(
    r"\b(?:versus|vs\.?|compared (?:with|to)|different from|differs? from)\s+", re.I
)
_BETWEEN = re.compile(r"\b(?:difference|differences) between (.+?) and (.+)", re.I)
_CODE = re.compile(r"^`([^`]+)`(?:\s|$)")
_SYMBOL = re.compile(r"(?<!\w)\$+[^\w\s`.,;:()$](?!\w)")


def _sides(query: str) -> tuple[str, str] | None:
    if divided := _DIVIDE.search(query):
        return query[: divided.start()], query[divided.end() :]
    if between := _BETWEEN.search(query):
        return between[1], between[2]
    return None


def _named(
    peers: list[Entry], query: str, side: Callable[[str], Hit]
) -> tuple[Entry, frozenset[str]] | None:
    # Optional operands can occur in every peer's signature. The leading code span
    # names the actual command; ordinary section titles are compared as written.
    labels = [name[1] if (name := _CODE.match(label)) else label for label, _, _ in peers]
    terms = [side(text_read(label)).terms for label in labels]
    used = Counter(term for found in terms for term in found)
    distinctive = [frozenset(term for term in found if used[term] == 1) for found in terms]
    scores = [
        (
            len(found),
            int(bool(found and re.search(r"(?<!\w)" + re.escape(label) + r"(?!\w)", query, re.I))),
        )
        for found, label in zip(distinctive, labels, strict=True)
    ]
    best = max(scores, default=(0, 0))
    winners = [i for i, score in enumerate(scores) if score == best]
    if not best[0] or len(winners) != 1:
        return None
    i = winners[0]
    return peers[i], terms[i]


def _reading(
    page: tuple[Block, ...],
    entry: Entry,
    detail: Callable[[str], Hit],
    subjects: frozenset[str],
    symbols: list[str],
    frequencies: Counter[str],
) -> tuple[Block, ...]:
    _, start, end = entry
    label = page[start].text.startswith("**") and page[start].text.endswith("**")
    choices = [i for i in range(start + label, end) if page[i].kind == "prose" and page[i].text]
    if not choices:
        return ()

    def relevance(i: int) -> tuple[int, float]:
        text = page[i].text
        # A named symbol can distinguish two paragraphs that both discuss the same rule.
        literal = sum(s in _SYMBOL.findall(text_read(text)) for s in symbols)
        words = detail(text).terms - subjects
        return literal, sum(1 / (1 + frequencies[w]) for w in sorted(words))

    best = max(choices, key=relevance)
    return (page[start], page[best]) if label else (page[best],)


def compared_sections(page: tuple[Block, ...], query: str) -> tuple[Block, ...]:
    sides = _sides(query)
    if not sides:
        return ()
    left, right = (_matcher(side, focused=True) for side in sides)
    options = []
    for peers in section_families(page, headed_ranges(page), signatures=True):
        a, b = _named(peers, sides[0], left), _named(peers, sides[1], right)
        if a and b and a[0] != b[0] and a[1] - b[1] and b[1] - a[1]:
            options.append((len(a[1] | b[1]), a, b))
    if not options:
        return ()
    _, a, b = max(options, key=lambda option: option[0])
    subjects = (left(query).terms & right(query).terms) | a[1] | b[1]
    match = _matcher(query, focused=True)
    frequencies = Counter(w for block in page for w in match(block.text).terms)
    symbols = _SYMBOL.findall(query)
    groups = [
        _reading(page, entry, match, subjects, symbols, frequencies)
        for entry, _ in sorted((a, b), key=lambda side: side[0][1])
    ]
    return groups[0] + groups[1] if all(groups) else ()
