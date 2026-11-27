"""Interpret table selectors using the source header and cell boundaries."""

import re
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import NamedTuple

from hearth.keyed_rows import parts

_WORD = re.compile(r"(?:(?<!\w)-(?=\d))?\w+(?:[-.'/\u2019]\w+)*")
_KEY = re.compile(r"(?:^|[_\W])(?:id|identifier|code|key|number|year|date|time|period)$")


def _words(value: str) -> tuple[str, ...]:
    return tuple(_WORD.findall(value.casefold()))


def _spans(words: tuple[str, ...]) -> Iterator[str]:
    return (
        " ".join(words[i : i + n])
        for n in range(min(12, len(words)), 0, -1)
        for i in range(len(words) - n + 1)
    )


@dataclass(frozen=True)
class Query:
    phrases: frozenset[str]
    label: Callable[[str], tuple[str, bool]]
    digits: frozenset[str]
    whole: str
    parts: tuple[str, ...] = ()

    @classmethod
    def parse(cls, query: str) -> "Query":
        words = _words(query)[:64]
        phrases = frozenset(_spans(words))

        @lru_cache(maxsize=8192)
        def label(cell: str) -> tuple[str, bool]:
            parts = _words(cell)
            full = " ".join(parts)
            if full and full in phrases:
                return full, True
            # Labels, unlike paragraphs, can identify a row by a whole-word fragment.
            if len(parts) <= 16:
                for part in _spans(parts):
                    if part in phrases and len(part) >= 2 and any(c.isalpha() for c in part):
                        return part, False
            return "", False

        digits = frozenset(re.findall(r"\d+", query))
        return cls(phrases, label, digits, " ".join(words), parts(query))


def _keys(first: Sequence[object], ids: frozenset[int]) -> tuple[frozenset[int], set[int]]:
    # A zero-padded integer is a code. Earlier numeric fields give context, not row matches.
    padded: set[int] = set()
    for i, value in enumerate(first):
        digits = str(value)
        if not digits.isdecimal():
            break
        if len(digits) > 1 and digits.startswith("0"):
            padded.add(i)
    ids = ids.union(padded)
    keys = set(ids).union(range(max(padded, default=-1)))
    for i, cell in enumerate(first):
        if i not in keys and not (isinstance(cell, str) and any(c.isalpha() for c in cell)):
            break
        keys.add(i)
    keys.add(0)
    return ids, keys


class RowMatch(NamedTuple):
    rank: tuple[int, int, int]
    indices: list[int]
    words: frozenset[str]  # the question's words the row's labels hold: its key
    found: frozenset[str]  # those words and the identifiers it matched


@dataclass(frozen=True)
class Columns:
    width: int
    keys: tuple[int, ...]
    identifiers: frozenset[int]
    selected: tuple[int, ...]
    catalog: tuple[str, ...]
    only_header: bool

    @classmethod
    def infer(cls, header: Sequence[object], first: Sequence[object], query: Query) -> "Columns":
        names = [" ".join(_words(str(v))) if v is not None else "" for v in header]
        ids = frozenset(i for i, k in enumerate(names) if _KEY.search(k) or k.endswith("year"))
        ids, keys = _keys(first[: len(header)], ids)
        selected = [i for i, key in enumerate(names) if key and key in query.phrases]
        # Only an unambiguous alphanumeric code prefix can abbreviate a measure.
        for word in query.phrases:
            if word.isalnum() and any(c.isdigit() for c in word) and any(c.isalpha() for c in word):
                matches = [i for i, key in enumerate(names) if key.startswith(word)]
                if len(matches) == 1 and matches[0] not in selected:
                    selected.append(matches[0])
        # In an all-text table the first value alone cannot distinguish keys from measures.
        measure_indices = set(range(len(header))) - keys or set(range(1, len(header))) - ids
        measures = [
            str(v) for i, v in enumerate(header) if i in measure_indices and v not in (None, "")
        ]
        # Keep codes sharing the question's numeric components visible in a wide catalog.
        measures.sort(key=lambda name: -len(query.digits.intersection(re.findall(r"\d+", name))))
        catalog = (
            ()
            if measure_indices.intersection(selected)
            else tuple(measures or [str(v) for v in header if v not in (None, "")])
        )
        return cls(
            len(header),
            tuple(sorted(keys)),
            ids,
            tuple(sorted(selected)),
            catalog,
            query.whole in names,
        )

    def projection(self, labels: list[int], limit: int) -> tuple[int, ...]:
        measures = [i for i in self.selected if i not in self.keys] or list(self.selected)
        other_labels = [i for i in labels if i not in self.keys]
        # Keep the requested value and its matching label even when keys alone fill the budget.
        order = (
            *self.keys[:1],
            *measures[:1],
            *other_labels[:1],
            *self.keys,
            *self.selected,
            *labels,
        )
        return tuple(sorted(list(dict.fromkeys(order))[:limit]))

    def match(self, row: Sequence[object], query: Query) -> RowMatch:
        indices: list[int] = []
        labels: set[str] = set()
        exact: set[str] = set()
        identifiers: set[str] = set()
        for i, cell in enumerate(row):
            if i >= self.width:
                break
            if cell is not None and i in self.identifiers and str(cell).casefold() in query.phrases:
                identifiers.add(str(cell).casefold())
            if isinstance(cell, str) and any(c.isalpha() for c in cell):
                part, full = query.label(cell)
                if part:
                    indices.append(i)
                    labels.update(part.split())
                    if full:
                        exact.add(part)
        rank = (len(labels), len(exact), len(identifiers))
        return RowMatch(rank, indices, frozenset(labels), frozenset(labels | identifiers))
