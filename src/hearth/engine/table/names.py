"""The names a question asks for: which rows they keep and which of them no row holds.

A name is a capitalised word of the question that is not a column's name, a function word
or a word that asks ("Which", "Show"). Names of one column are alternatives, with or without
commas between them, and a part of the question may hold a name beside its other words.
"""

import re
from collections.abc import Iterable

from hearth.engine.table.query import FUNCTION_WORDS

_WORD = re.compile(r"\w+(?:[-.'/\u2019]\w+)*")
_ASKING = frozenset(
    {
        "what", "which", "who", "whom", "whose", "when", "where", "why", "how", "is", "are",
        "was", "were", "do", "does", "did", "give", "show", "find", "list", "get", "tell",
        "return", "please", "total", "average", "median", "mean", "number", "count", "all",
        "each", "every",
    }
)  # fmt: skip


def _name_words(text: str, columns: frozenset[str]) -> list[str]:
    """The question's words in order, with each one that is not a name replaced by ""."""
    return [
        word
        if word[:1].isupper()
        and (lower := word.casefold()) not in columns
        and lower not in FUNCTION_WORDS
        and lower not in _ASKING
        else ""
        for word in _WORD.findall(text)
    ]


def part_names(parts: tuple[str, ...], columns: frozenset[str]) -> list[frozenset[str]]:
    """Each part's names; a part without one (a measure or a year alone) gives none."""
    found = []
    for part in parts:
        if named := frozenset(w.casefold() for w in _name_words(part, columns) if w):
            found.append(named)
    return found


def kept_keys(keys: list[frozenset[str]], wanted: list[frozenset[str]]) -> list[frozenset[str]]:
    """The keys that answer one of the question's parts, in the order given.

    A part answered by a key holding all its names is one name, or a name with its place
    ("Austin city Texas"): only such keys answer it, so San Antonio ("San", "Texas") does
    not. A part no key holds whole names several things ("India Russian Federation, United
    States of America Wheat Production 2022" lost India and the Russian Federation, then
    the United States, 2026-11-30): every key holding one of its names answers it.
    """
    if not wanted:
        return keys
    answering: set[frozenset[str]] = set()
    for names in wanted:
        holders = [key for key in keys if names <= key]
        answering.update(holders or [key for key in keys if names & key])
    return [key for key in keys if key in answering]


def unheld(
    question: str,
    held: Iterable[frozenset[str]],
    columns: frozenset[str],
    known: frozenset[str] = frozenset(),
) -> list[str]:
    """The question's names that no kept row holds, as written, adjacent words together.

    "wheat production 2022 India Russia United States" read India's and the United States'
    rows and said nothing of Russia, which the file writes "Russian Federation". `known`
    are words some row is known to hold, though none of the kept rows does.
    """
    covered = frozenset().union(*held) | known
    runs: list[list[str]] = [[]]
    for word in _name_words(question, columns):
        if word and word.casefold() not in covered:
            runs[-1].append(word)
        elif runs[-1]:
            runs.append([])
    return [" ".join(run) for run in runs if run]
