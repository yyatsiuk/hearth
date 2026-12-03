"""A table the question names by its subject is kept whole, with the line that dates it.

A multi-part question about a fund ("expense ratio; 10 year average annual total return
as of; ...") was answered with prose and calendar-year tables while the page's own
"Expense ratio" and "Total returns" tables, and their "as of" line, were skipped
(investor.vanguard.com, 2026-11-26). The Federal Reserve's open market page lost its
"target federal funds rate or range" table to paragraphs that mention the range.
"""

import re
from collections.abc import Sequence
from dataclasses import replace

from hearth.answers.passages.blocks import Block, Heading
from hearth.answers.passages.table_headers import explicit_caption, table_caption
from hearth.text.match_text import compatible

_WORD = re.compile(r"[^\W_]+")
_YEAR = re.compile(r"(?:19|20)\d{2}")
_AS_OF = re.compile(r"\bas of\b.*\d|\d.*\bas of\b", re.I)
_STOP = frozenset(
    ("a", "an", "the", "of", "for", "and", "or", "to", "in", "on", "by", "as", "at", "is",
     "are", "what", "which", "how", "with", "from", "per", "vs", "s")
)  # fmt: skip
_SHARE = 0.5  # of the budget, for all subject tables together
_LOOK_BACK = 6  # blocks between a section's "as of" line and its table
_STRONG = 4  # shared words that name a long heading's subject on their own


def _words(text: str) -> frozenset[str]:
    words = (w.casefold() for w in _WORD.findall(compatible(text)))
    return frozenset(w[:-1] if len(w) > 3 and w.endswith("s") else w for w in words) - _STOP


def _filed(path: tuple[Heading, ...]) -> int:
    """The depth of the heading a table is filed under, past its caption or date line."""
    k = len(path) - 1
    while k >= 0 and (path[k].table or path[k].caption or _AS_OF.search(path[k].title)):
        k -= 1
    return k


def _owner(page: Sequence[Block], i: int) -> tuple[Heading, int] | None:
    """The heading a table is filed under; for a year heading, the sibling above it."""
    path = page[i].path
    k = _filed(path)
    if k < 0:
        return None
    if not _YEAR.fullmatch(path[k].title.strip()):
        return path[k], k
    for block in reversed(page[:i]):
        j = _filed(block.path)
        if (
            j == k
            and block.path[:k] == path[:k]
            and not _YEAR.fullmatch(block.path[k].title.strip())
        ):
            return block.path[k], k
    return None


def _subject(page: Sequence[Block], i: int, owner: Heading) -> frozenset[str]:
    """A table's own caption names its subject; without one, the heading it is filed under.

    A "Periodic fees" table under "Calibration intervals" does not answer a question about
    calibration intervals.
    """
    for heading in reversed(page[i].path):
        if heading.caption and explicit_caption(heading.title):
            return _words(heading.title)
    caption = " ".join(b.text for b in table_caption(page, i) if not _AS_OF.search(b.text))
    return _words(caption or owner.title)


def _names(subject: frozenset[str], question: frozenset[str]) -> bool:
    shared = subject & question
    return len(shared) >= 2 and (2 * len(shared) >= len(subject) or len(shared) >= _STRONG)


def _as_of(page: Sequence[Block], i: int) -> int | None:
    for j in range(i - 1, max(-1, i - 1 - _LOOK_BACK), -1):
        block = page[j]
        if block.path != page[i].path or block.kind != "prose":
            return None
        if len(block.text) <= 60 and _AS_OF.search(block.text):
            return j
    return None


def subject_tables(
    page: tuple[Block, ...], query: str, limit: int
) -> tuple[tuple[Block, ...], tuple[tuple[int, ...], ...]]:
    """The page, with year tables filed under their subject, and the groups to keep."""
    question = _words(query)
    groups: list[tuple[int, ...]] = []
    seen: set[int] = set()
    room = int(limit * _SHARE)
    blocks = list(page)
    for i, block in enumerate(page):
        filed = _owner(page, i) if block.kind == "table" else None
        if (
            filed is None
            or filed[0].number in seen
            or not _names(_subject(page, i, filed[0]), question)
        ):
            continue
        owner, k = filed
        # The first table under a subject is its latest (a year's table, "Recent returns").
        seen.add(owner.number)
        if owner is not block.path[k]:
            blocks[i] = replace(block, path=(*block.path[:k], owner, *block.path[k:]))
        # A date line the reader made the table's caption already travels with it.
        dated = None if k < len(block.path) - 1 else _as_of(page, i)
        group = (i,) if dated is None else (dated, i)
        size = sum(len(page[j].text) + 2 for j in group) + len(owner.line)
        if size <= room:
            groups.append(group)
            room -= size
    return tuple(blocks), tuple(groups)
