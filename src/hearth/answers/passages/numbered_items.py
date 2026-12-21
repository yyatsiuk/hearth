"""A numbered item that runs over several paragraphs keeps its number when asked for by it.

A long patent claim or procedure step is printed as a first paragraph that carries the
number and plain paragraphs below it. A question for "claim 1 ..." can match only a plain
paragraph, which then reads as part of no item at all. This finds the paragraph that
carries the number of the item a shown block belongs to, and only when the question named
that number with the item's own label.
"""

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass

from hearth.answers.passages.blocks import Block

# Labels a printed run of numbered paragraphs goes by. A closed set: "top 3 results" or
# "returns 2 values" name a count, not an item.
_LABEL = r"claim|item|step|clause|point|requirement|rule|article|paragraph|entry|exercise"
_ASKED = re.compile(
    rf"(?<![\w-])({_LABEL})s?\s*(?:no\.?\s*|number\s+|#)?"
    r"(\d{1,3}(?:\s*(?:,|and|&)\s*\d{1,3})*)(?![\w.]*\d)",
    re.I,
)
_NUMBER = re.compile(r"\d{1,3}")
# The number a block opens with: "3. ", "3) " or the escaped "3\. " the reader writes so
# that Markdown does not turn it into a list. Indented markers are nested lists.
_START = re.compile(r"(\d{1,3})\\?[.)]\s+\S")
# A first paragraph larger than this share of the room would crowd out the answer.
_ROOM_SHARE = 5


@dataclass(frozen=True, slots=True)
class Governed:
    """The paragraph carrying an item's number, and the shown blocks that need it."""

    start: int
    anchors: tuple[int, ...]


def asked_items(query: str) -> Mapping[int, frozenset[str]]:
    """The item numbers a question names, each with the labels it used."""
    asked: dict[int, set[str]] = {}
    for match in _ASKED.finditer(query):
        for number in _NUMBER.findall(match[2]):
            asked.setdefault(int(number), set()).add(match[1].casefold())
    return {number: frozenset(labels) for number, labels in asked.items()}


def _starts(page: Sequence[Block]) -> dict[int, int]:
    return {
        i: int(m[1])
        for i, block in enumerate(page)
        if block.kind == "prose" and block.text[:1].isdecimal() and (m := _START.match(block.text))
    }


def _carrier(page: Sequence[Block], starts: Mapping[int, int], shown: int) -> int | None:
    """The nearest paragraph above `shown`, in its own section, that opens with a number."""
    if shown in starts:
        return None
    path = page[shown].path
    for k in range(shown - 1, -1, -1):
        if page[k].path != path:
            return None  # A heading, or the end of a table, closes the item.
        if k in starts:
            return k
    return None


def _in_run(page: Sequence[Block], starts: Mapping[int, int], first: int) -> bool:
    """The number belongs to a sequence: its neighbour in the same section is one off."""
    order = sorted(starts)
    at = order.index(first)
    number = starts[first]
    for other, step in ((at - 1, -1), (at + 1, 1)):
        if 0 <= other < len(order):
            k = order[other]
            if page[k].path == page[first].path and starts[k] == number + step:
                return True
    return False


def _labelled(
    page: Sequence[Block], starts: Mapping[int, int], first: int, labels: Collection[str]
) -> bool:
    """The section or the run's own paragraphs call these items by the question's label."""
    path = page[first].path
    texts = [h.title for h in path] + [page[k].text for k in starts if page[k].path == path]
    return any(re.search(rf"\b{label}s?\b", text, re.I) for label in labels for text in texts)


def governing_starts(
    page: Sequence[Block],
    query: str,
    shown: Sequence[int],
    copies: Mapping[int, str],
    limit: int,
) -> tuple[Governed, ...]:
    """Number-carrying paragraphs missing above shown blocks of a requested item."""
    asked = asked_items(query)
    if not asked:
        return ()
    starts = _starts(page)
    present = set(shown)
    anchors: dict[int, list[int]] = {}
    for i in shown:
        k = _carrier(page, starts, i)
        if k is None or k in present or k in copies or starts[k] not in asked:
            continue
        if len(page[k].text) * _ROOM_SHARE > limit or page[i].kind != "prose":
            continue
        if _in_run(page, starts, k) and _labelled(page, starts, k, asked[starts[k]]):
            anchors.setdefault(k, []).append(i)
    return tuple(Governed(k, tuple(found)) for k, found in sorted(anchors.items()))
