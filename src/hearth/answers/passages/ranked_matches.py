"""The query and candidates used for passage ranking, including retry and repeat handling."""

import re
from dataclasses import replace

from hearth.answers.passages.back_matter import asks_for_back_matter, back_matter
from hearth.answers.passages.blocks import Block, prefix
from hearth.answers.passages.literal import Asked
from hearth.answers.passages.ranking import Candidate, Evidence, lexical_matcher, rank
from hearth.answers.passages.repeats import repeated
from hearth.answers.passages.spelling import SUBSCRIPT, assignment, separate_scripts
from hearth.answers.passages.wanted import DATE_TERM
from hearth.reply_memo import per_reply
from hearth.text.match_text import compatible

type _Groups = tuple[tuple[int, ...], ...]


@per_reply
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
        ranked = [c for c in ranked if not common.issuperset(t for t in c.terms if t != DATE_TERM)]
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


def body_matches(
    page: tuple[Block, ...], ranked: list[Candidate], evidence: Evidence, question: str
) -> list[Candidate]:
    """Reference and link sections compete only with what the page's own text lacks."""
    if asks_for_back_matter(question) or not (back := back_matter(page)):
        return ranked
    body = [c for c in ranked if not back.issuperset(c.unit.indices)]
    if not body:
        return ranked

    def words(candidate: Candidate) -> set[str]:
        # A source's own date says nothing about whether the entry answers.
        return set(candidate.terms) - {DATE_TERM}

    def weight(candidate: Candidate) -> float:
        return sum(evidence.weights[t] for t in sorted(words(candidate)))

    held = set().union(*map(words, body))
    most = max(map(weight, body))
    return [
        c
        for c in ranked
        if not back.issuperset(c.unit.indices) or not words(c) <= held or weight(c) > most
    ]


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


def equation_groups(page: tuple[Block, ...], query: str) -> _Groups:
    names = SUBSCRIPT.findall(query)
    if not names:
        return ()
    symbols = {f"{base}_{sub}" for base, sub in names}
    symbols.update(set(re.findall(r"\b[A-Za-z]\b", query)) - {"a", "A", "I"})
    match = lexical_matcher(query)
    candidates = [(i, compatible(b.text)) for i, b in enumerate(page) if "=" in b.text]
    chosen = set()
    for name in sorted(symbols):
        pattern = assignment(name)
        hits = [i for i, text in candidates if pattern.search(text)]
        if hits:
            # A pilot and a production model can give the same variable different values.
            def relevance(i: int) -> tuple[int, float]:
                hit = match(prefix(None, page[i]) + page[i].text)
                return len(hit.terms), hit.quality

            chosen.add(max(hits, key=relevance))
    return tuple((i,) for i in sorted(chosen))
