"""In evidence, a section headed by the question's word outranks a line that only repeats it.

docs/DESIGN.md section 10, Evidence for a question. Asked "北京 港澳通行证 续签 办理流程"
(the process of renewing a travel permit in Beijing), bj.bendibao.com's renewal guide was
quoted by its breadcrumb alone, and another page by "办事指南 打开APP" and a lone label
(2026-11-30): in a script written without spaces every word of the question is on nearly
every line of such a page, so the short line that holds them all wins. The guide's section
"## 办理流程" lists the four ways to apply, which repeat no word of the question.

A navigation trail, a lone label or an app prompt (a short line with no sentence, mostly the
question's own words and links, or none of them) ranks below the opening text of a section
whose heading holds a distinctive word of the question (passage_headed.py). That rule reads
question words written in such a script only, so other replies do not change.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import replace
from typing import TYPE_CHECKING

from hearth.answers.passages.blocks import Block
from hearth.answers.passages.headed import headed_sections

if TYPE_CHECKING:
    from hearth.answers.evidence.ranking import Offer

# A clause or sentence mark, in either script; a colon still ends a label ("续签种类" and one).
_SENTENCE = re.compile(r"[。！？!?，,；;]|\.(?=\s|$)")  # noqa: RUF001
_LINK = re.compile(r"!?\[([^\]\n]*)\]\([^()\s]*\)|https?://\S+")
_LABEL_CHARS = 120
# A label's standing ends below the section's at any distance from the page's opening
# (passage_ranking._opening_priorities at most doubles a score).
_BELOW = 2.5


def _label(page: Sequence[Block], offer: Offer) -> bool:
    """A short line with no sentence that is mostly the question's words, or has none."""
    parts = [page[j] for j in offer.unit.indices]
    if any(b.kind != "prose" or "\n" in b.text.strip() for b in parts):
        return False
    text = " ".join(_LINK.sub(r"\1", b.text) for b in parts)
    if len(text) > _LABEL_CHARS or _SENTENCE.search(text):
        return False
    if not any(offer.hits[j] for j in offer.unit.indices):
        return True  # an opening chosen for the title's words: "打开APP"
    rest = text.casefold()
    for term in sorted(offer.terms, key=len, reverse=True):
        rest = rest.replace(term, " ")
    return 2 * sum(c.isalnum() for c in rest) <= sum(c.isalnum() for c in text)


def _section(
    page: Sequence[Block],
    group: tuple[int, ...],
    like: Offer,
    weights: dict[str, float],
    count: int,
) -> Offer:
    title = page[group[0]].path[-1].title.casefold()
    terms = frozenset(t for t in weights if t in title).union(*(like.hits[i] for i in group))
    ordered = tuple(sorted(terms))
    # The full opening, else its first lines; a lone label line is not offered again.
    shorter = tuple(group[:k] for k in range(len(group) - 1, 1, -1))
    number = page[group[0]].path[-1].number
    return replace(
        like,
        unit=replace(like.unit, indices=group, alternatives=shorter),
        section=(number * count + like.source) * 2,  # as evidence_ranking._priority numbers it
        terms=ordered,
        weight=sum(weights[t] for t in ordered),
        start=page[group[0]].start,
        figures=(),
        answer=False,
        primary=False,
    )


def headed_first(
    page: Sequence[Block],
    picks: list[Offer],
    question: str,
    limit: int,
    weights: dict[str, float],
    count: int,
) -> list[Offer]:
    """One page's offers with its headed sections ranked above its label lines.

    A section takes the strongest label's score; the labels fall below it.
    """
    labels = {i for i, p in enumerate(picks) if not p.snippet and _label(page, p)}
    if not labels:
        return picks
    groups = headed_sections(tuple(page), question, limit)
    if not groups:
        return picks
    strongest = max((picks[i] for i in labels), key=lambda p: p.score)
    sections = [_section(page, g, strongest, weights, count) for g in groups]
    floor = strongest.score / _BELOW
    # A passage inside a section is offered with it, never a second time beside it.
    inside = {j for g in groups for j in g}
    kept = [
        replace(p, score=min(p.score, floor)) if i in labels else p
        for i, p in enumerate(picks)
        if p.snippet or inside.isdisjoint(p.unit.indices)
    ]
    return kept + sections
