"""A numeral used as an example can name its notation without appearing verbatim."""

import re
from collections.abc import Iterator

from hearth.passage_blocks import Block
from hearth.passage_entries import headed_ranges
from hearth.passage_literal import text_read
from hearth.passage_ranking import _matcher

_NOTATIONS = (
    (r"[+-]?\d+(?:\.\d+)?e[+-]?\d+", r"(?:exponential|scientific)(?: notation)?"),
    (r"0x[0-9a-f]+", r"hexadecimal|base[- ]16"),
    (r"0o[0-7]+", r"octal|base[- ]8"),
    (r"0b[01]+", r"binary|base[- ]2"),
)
_EXAMPLE = re.compile(
    r"\b(?:like|such as|for example|parse|notation|format|literal)\b|\be\.g\.", re.I
)
_OPTION = re.compile(r"(?<![\w-])--[a-zA-Z][\w-]*(?![\w-])")
_TRADEOFF = re.compile(
    r"\b(?:overhead|trade-?offs?|drawbacks?|risks?|costs?|penalt(?:y|ies)|precision|performance)\b",
    re.I,
)
_CAUTION = re.compile(
    r"\b(?:warn\w*|caution|overhead|slower|more expensive|requires? more|"
    r"lose[sd]?|loss|at the (?:cost|expense)|only if)\b",
    re.I,
)


def _entries(
    page: tuple[Block, ...], option: str
) -> Iterator[tuple[Block | None, tuple[Block, ...]]]:
    for heading, (start, end) in headed_ranges(page).items():
        if option in _OPTION.findall(heading.title):
            yield None, page[start:end]
    for i, block in enumerate(page):
        if not (block.text.startswith("**") and block.text.endswith("**")):
            continue
        if option not in _OPTION.findall(block.text):
            continue
        # Bash-style switches often have several bold aliases before one definition.
        start = i + 1
        while start < len(page) and page[start].text.startswith("**"):
            start += 1
        end = start
        while (
            end < len(page) and page[end].path == block.path and not page[end].text.startswith("**")
        ):
            end += 1
        yield block, page[start:end]


def number_format_answer(page: tuple[Block, ...], query: str) -> tuple[Block, ...]:
    """Follow an option cited for the format into that option's own cautions, if asked."""
    if not _EXAMPLE.search(query):
        return ()
    names = [
        label
        for numeric, label in _NOTATIONS
        if re.search(r"(?<![\w.])(?:" + numeric + r")(?!\w|\.\w)", query, re.I)
    ]
    if len(names) != 1:
        return ()
    printed = re.compile(r"\b(?:" + names[0] + r")\b", re.I)
    hits = [
        (block, options)
        for block in page
        if block.kind == "prose"
        and printed.search(text_read(block.text))
        and (options := _OPTION.findall(text_read(block.text)))
    ]
    if len(hits) != 1 or len(set(hits[0][1])) != 1:
        return ()
    answer, options = hits[0]
    groups = list(_entries(page, options[0]))
    if len(groups) != 1 or not groups[0][1]:
        return ()
    label, scope = groups[0]
    chosen = (answer,)
    if _TRADEOFF.search(query):
        match = _matcher(query, focused=True)
        cautions = [b for b in scope if b.kind == "prose" and _CAUTION.search(b.text)]
        if not cautions:
            return ()
        warning = max(cautions, key=lambda b: len(match(b.text).terms))
        if warning != answer:
            related = (warning, label) if label else (warning,)
            chosen = tuple(sorted((answer, *related), key=lambda b: b.start))
    return chosen
