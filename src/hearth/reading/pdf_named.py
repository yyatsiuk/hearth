"""The page a query names, and the order in which a scanned PDF's pages are recognised for it.

A scan has no text to search until its pages are recognised, about half a second each, so the
named page and its neighbours come first and answer the call unless the named page is blank
(docs/DESIGN.md 5). Positions are counted from 1 in the file; a printed number can differ, and
is looked up in the file's page labels and in the numbers read at the pages' edges.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

_ORDINALS = (
    "first",
    "second",
    "third",
    "fourth",
    "fifth",
    "sixth",
    "seventh",
    "eighth",
    "ninth",
    "tenth",
)
_NAMED = re.compile(
    r"\b(?:pages?|pp?\.)\s*(\d{1,5})(?:\s*(?:-|\u2013|\u2014|to|and|through)\s*(\d{1,5}))?(?!\d|[.,]\d)"
    r"|\b(\d{1,5})(?:st|nd|rd|th)\s+page\b"
    rf"|\b({'|'.join(_ORDINALS)})\s+page\b",
    re.I,
)
_SPAN = 10  # A longer range is read from its start, in order.


@dataclass(frozen=True)
class Request:
    first: int
    last: int

    @property
    def key(self) -> str:
        return f"{self.first}-{self.last}" if self.last > self.first else str(self.first)


def request(query: str, first_page: int = 1) -> Request | None:
    """The pages a query asks for; `first_page` counts as naming its page.

    A page before first_page is one the caller has read past: a continuation reads in order.
    """
    if found := _NAMED.search(query):
        low, high, nth, ordinal = found.groups()
        first = int(low or nth or _ORDINALS.index(ordinal.lower()) + 1)
        last = max(first, min(int(high or first), first + _SPAN - 1))
        return Request(first, last) if 0 < first >= first_page else None
    return Request(first_page, first_page) if first_page > 1 else None


def _around(positions: Sequence[int], total: int) -> list[int]:
    """These pages, then the one after and the one before (positions from 1)."""
    near = [*positions, max(positions) + 1, min(positions) - 1] if positions else []
    return [p for p in dict.fromkeys(near) if 0 < p <= total]


@dataclass
class Plan:
    """Which pages to read next: named and labelled, then printed, then the rest in order."""

    wanted: Request
    total: int
    first_page: int
    labelled: tuple[int, ...] = ()  # Where the file's page labels put the named pages.
    printed: tuple[int, ...] = ()  # Where the numbers printed on the pages put them.
    went_on: bool = False
    _stage: int = field(default=0, repr=False)

    @property
    def named(self) -> list[int]:
        return [p for p in range(self.wanted.first, self.wanted.last + 1) if p <= self.total]

    def start(self) -> list[int]:
        core = [*self.named, *self.labelled]
        return list(dict.fromkeys([*core, *_around(self.named, self.total)]))

    def more(self, done: Mapping[int, str]) -> list[int]:
        """The pages to read once those planned are done: `done` maps position to its text."""
        if self._stage == 0:
            self._stage = 1
            if (shift := printed_shift(done)) and 0 < self.wanted.first + shift <= self.total:
                self.printed = tuple(p + shift for p in self.named if p + shift <= self.total)
                if new := [p for p in _around(self.printed, self.total) if p not in done]:
                    return new
        if self._stage == 1:
            self._stage = 2
            if not self._answered(done):
                self.went_on = True
                return [p for p in range(self.first_page, self.total + 1) if p not in done]
        return []

    def _answered(self, done: Mapping[int, str]) -> bool:
        """Whether a named page has text. A question seldom shares words with the page it names
        (a title page, a table), so words are no sign of the answer."""
        pages = (*self.named, *self.labelled, *self.printed)
        return any(done.get(p, "").strip() for p in pages)


def printed_shift(done: Mapping[int, str]) -> int:
    """Position minus printed number, when two pages agree on one that is not zero."""
    seen: dict[int, int] = {}
    for position, text in done.items():
        lines = [line.strip(" #-\u2013\u2014|[]().") for line in text.splitlines() if line.strip()]
        edges = {line for line in (*lines[:2], *lines[-2:]) if line.isdecimal() and len(line) < 5}
        for shift in {position - int(line) for line in edges}:
            seen[shift] = seen.get(shift, 0) + 1
    best = max(seen, key=lambda shift: (seen[shift], -abs(shift)), default=0)
    return best if best and seen[best] >= 2 and seen[best] > seen.get(0, 0) else 0


def spans(pages: Sequence[int]) -> str:
    """ "1-3, 20" for the sorted page numbers 1, 2, 3, 20."""
    runs: list[list[int]] = []
    for page in pages:
        if runs and page == runs[-1][1] + 1:
            runs[-1][1] = page
        else:
            runs.append([page, page])
    return ", ".join(f"{a}-{b}" if b > a else str(a) for a, b in runs)
