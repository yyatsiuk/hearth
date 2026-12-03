"""Rows grouped by the question's words they hold, so every named key keeps its rows.

Shared by the CSV and XLSX scan and by the JSON and XML selection reply.
"""

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from hearth.text.match_text import compatible

_PARTS = re.compile(r"[;,]|\b(?:and|or|vs\.?|versus)\b", re.I)
_WORD = re.compile(r"\w+(?:[-.'/\u2019]\w+)*")


def words(text: str) -> list[str]:
    """Words as a question's names are split: "Population," is the column word "population"."""
    return _WORD.findall(compatible(text).casefold())


def parts(query: str) -> tuple[str, ...]:
    """The question's parts: "Austin city, San Jose city, POPESTIMATE2025" has three."""
    return tuple(part.strip() for part in _PARTS.split(query) if _WORD.search(part))


@dataclass
class Group[Item]:
    rank: tuple[int, ...]
    count: int = 0
    rows: list[Item] = field(default_factory=list)
    tail: bool = False  # the last row is the key's latest, not the next in order


@dataclass
class KeyGroups[Item]:
    """The best rows of each key: the set of question words a row's cells matched.

    The Census places file asked for Austin and San Jose returned only San Jose: its name
    matched more of the question's words (2026-11-26 civic re-run).
    """

    capacity: int
    groups: dict[frozenset[str], Group[Item]] = field(default_factory=dict)

    def add(self, key: frozenset[str], rank: tuple[int, ...], item: Item) -> None:
        group = self.groups.get(key)
        if group is None or rank > group.rank:
            group = self.groups[key] = Group(rank)
        elif rank < group.rank:
            return
        group.count += 1
        if len(group.rows) < self.capacity:
            group.rows.append(item)
        else:
            group.rows[-1] = item
            group.tail = True

    def kept(self, order: list[str], wanted: list[frozenset[str]]) -> list[Group[Item]]:
        """Keys no other key contains and that hold a part's names, in the question's order.

        "Austin city Texas, San Jose city California" must not keep San Antonio, whose key
        {san, city, texas} no other key contains but which holds neither part's names.
        """
        keys = self.maximal(order)
        if wanted:
            keys = [key for key in keys if any(names <= key for names in wanted)]
        return [self.groups[key] for key in keys]

    def maximal(self, order: list[str]) -> list[frozenset[str]]:
        """Keys no other key contains, in the order the question names their words."""
        keys = [key for key in self.groups if not any(key < other for other in self.groups)]

        def first(key: frozenset[str]) -> int:
            return min((order.index(word) for word in key if word in order), default=len(order))

        return sorted(keys, key=first)


def alternate[Item](groups: list[Group[Item]], capacity: int) -> list[Item]:
    """The first row of each key before a second row of any."""
    rows: list[Item] = []
    depth = 0
    while len(rows) < capacity and any(depth < len(group.rows) for group in groups):
        rows.extend(group.rows[depth] for group in groups if depth < len(group.rows))
        depth += 1
    return rows[:capacity]


def names(
    question: tuple[str, ...], columns: frozenset[str], norm: Callable[[str], str] = str.casefold
) -> list[frozenset[str]]:
    """Each part's names: its capitalised words that are not column names."""
    found = []
    for part in question:
        words = [word for word in _WORD.findall(part) if norm(word) not in columns]
        if (named := frozenset(norm(word) for word in words if word[:1].isupper())) and len(
            words
        ) <= 5:
            found.append(named)
    return found


def missing(
    question: tuple[str, ...],
    found: Iterable[frozenset[str]],
    columns: frozenset[str],
    norm: Callable[[str], str] = str.casefold,
) -> list[str]:
    """The names no row holds, part by part: "San Jose city population" is answered by San Jose.

    Only the names are reported, as written. "Seattle, WA combined rate" on a file with no
    state column said "No row matched: WA combined rate", which read as a failed filter.
    """
    covered = frozenset().union(*found)
    absent = []
    for part in question:
        named = names((part,), columns, norm)
        if named and not named[0] <= covered:
            words = [word for word in _WORD.findall(part) if norm(word) not in columns]
            absent.append(" ".join(word for word in words if word[:1].isupper()))
    return absent
