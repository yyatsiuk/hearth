"""A question about both ends of a lifetime can span two sibling definitions."""

import re
from collections import defaultdict
from itertools import groupby

from hearth.passage_blocks import Block, Heading
from hearth.passage_budget import opening
from hearth.passage_literal import text_read
from hearth.passage_ranking import _matcher
from hearth.search.words import STOP

_START = re.compile(
    r"\b(?:start(?:s|ed|ing|up)?|begins?|beginning|began|creation|creat(?:e[ds]?|ing)|"
    r"open(?:s|ed|ing)?|launch(?:es|ed|ing)?|spawn(?:s|ed|ing)?)\b",
    re.I,
)
_END = re.compile(
    r"\b(?:ends?|ending|ended|stop(?:s|ped|ping)?|terminat(?:e[ds]?|ing|ion)|"
    r"destruction|destroy(?:s|ed|ing)?|clos(?:e[ds]?|ing|ure)|exit(?:s|ed|ing)?|shutdown)\b",
    re.I,
)
_WORD = re.compile(r"[a-z0-9_]+")
_INLINE = re.compile(r"`([\w.-]+)`")
type Entry = tuple[bool, tuple[Block, ...]]


def _entity(title: str) -> tuple[bool, frozenset[str]] | None:
    text = text_read(title).casefold()
    starts = bool(_START.search(text))
    if starts == bool(_END.search(text)):
        return None
    subject = frozenset(_WORD.findall(_END.sub(" ", _START.sub(" ", text)))) - STOP
    return (starts, subject) if 0 < len(subject) <= 4 else None


def _statement(group: tuple[Block, ...], phase: re.Pattern[str], subject: frozenset[str]) -> Block:
    # The defining statement normally names the event and its subject. Later
    # examples can repeat the question's words while illustrating just one case.
    return max(
        group,
        key=lambda b: (bool(phase.search(b.text)), subject <= set(_WORD.findall(b.text.lower()))),
    )


def lifecycle_passages(page: tuple[Block, ...], query: str, limit: int) -> tuple[Block, ...]:
    """Find both events only when the headings agree about whose lifetime they describe."""
    if not _START.search(query) or not _END.search(query):
        return ()
    peers: dict[tuple[tuple[Heading, ...], int, frozenset[str]], list[Entry]] = defaultdict(list)
    for path, it in groupby(page, key=lambda b: b.path):
        if not path or not (entity := _entity(path[-1].title)):
            continue
        starts, subject = entity
        prose = tuple(b for b in it if b.kind == "prose" and b.text and not b.text.endswith(":"))
        if prose:
            peers[path[:-1], path[-1].level, subject].append((starts, prose))
    match = _matcher(query, focused=True)
    detail = match(_START.sub(" ", _END.sub(" ", query))).terms
    answers = []
    for (_, _, subject), entries in peers.items():
        if len(entries) != 2 or entries[0][0] == entries[1][0]:
            continue
        statements = tuple(
            _statement(group, _START if starts else _END, subject) for starts, group in entries
        )
        if not subject <= set(_WORD.findall(query.lower())):
            # A manual can use a different noun. Its rule must tie the queried
            # code name directly to that event, and its entry must support an
            # independent part of the question besides that name.
            anchors = {
                t.lower()
                for b in statements
                if subject <= set(_WORD.findall(b.text.lower()))
                for t in _INLINE.findall(b.text)
            } & detail
            if not anchors or not any(
                match(b.text).terms & (detail - anchors) for _, group in entries for b in group
            ):
                continue
        answers.append(statements)
    if len(answers) != 1:
        return ()
    pair = answers[0]
    return pair if opening(pair, limit) == pair else ()
