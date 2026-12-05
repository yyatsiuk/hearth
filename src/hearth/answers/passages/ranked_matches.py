"""The query and candidates used for passage ranking, including retry and repeat handling."""

import re
from dataclasses import replace

from hearth.answers.passages.blocks import Block
from hearth.answers.passages.literal import Asked
from hearth.answers.passages.ranking import Candidate, Evidence, rank
from hearth.answers.passages.repeats import repeated
from hearth.answers.passages.spelling import separate_scripts
from hearth.text.match_text import compatible

type _Groups = tuple[tuple[int, ...], ...]


def _phrase_plurals(query: str, markdown: str) -> str:
    # A search for "industrial zone" missed the zoning rule written as "industrial zones".
    # Recover a missing query term without giving an already-matched noun a second vote.
    if '"' in query or "`" in query:
        return query
    pairs = re.findall(r"(?=\b([a-z]{3,})\s+([a-z]{3,})\b)", query.lower())
    if not pairs:
        return query
    page = separate_scripts(compatible(markdown).lower())
    plurals: dict[str, None] = {}
    for lead, noun in pairs:
        phrase = f"{lead} {noun}s"
        if (
            not noun.endswith("s")
            and phrase in page
            and re.search(rf"\b{phrase}\b", page)
            and not re.search(rf"\b{noun}\b", page)
        ):
            plurals[noun + "s"] = None
    return " ".join((query, *plurals)) if plurals else query


def _distinct_matches(
    ranked: list[Candidate], asked: Asked | None, common: frozenset[str]
) -> tuple[list[Candidate], Asked | None]:
    """A common script word cannot re-admit the same passage through ordinary ranking."""
    if common:
        ranked = [c for c in ranked if not common.issuperset(c.terms)]
        if asked:
            asked = replace(asked, terms=tuple(t for t in asked.terms if t not in common))
    return ranked, asked


def ranking_query(query: str, asked: Asked | None, markdown: str) -> str:
    if asked and asked.compounds:
        # A printed alternative can rank a passage but adds no requested word to its title.
        query = " ".join((query, *asked.compounds))
    return _phrase_plurals(query, markdown)


def ranked_matches(
    page: tuple[Block, ...],
    query: str,
    max_chars: int,
    copies: dict[int, str],
    required: re.Pattern[str] | None,
    asked: Asked | None,
    common: frozenset[str],
) -> tuple[list[Candidate], Evidence, re.Pattern[str] | None, Asked | None]:
    ranked, evidence = rank(page, query, max_chars, copies, required=required, phrases=True)
    if required is not None and not ranked:
        # Every line holding the reference was already shown in this conversation.
        required = None
        ranked, evidence = rank(page, query, max_chars, copies, phrases=True)
    ranked, asked = _distinct_matches(ranked, asked, common)
    return ranked, evidence, required, asked


def unique_matches(
    page: tuple[Block, ...],
    ranked: list[Candidate],
    pinned: _Groups,
) -> tuple[list[Candidate], _Groups, frozenset[int]]:
    # A second copy of the page's own text is never shown (passage_repeats.py).
    repeats = repeated(page)
    if repeats:
        pinned = tuple(g for group in pinned if (g := tuple(i for i in group if i not in repeats)))
        ranked = [c for c in ranked if not repeats.issuperset(c.unit.indices)]
    return ranked, pinned, repeats
