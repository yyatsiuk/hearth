"""Pick the blocks of a page that fit the budget, pinned groups and neighbours included."""

import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass

from hearth.answers.passages.addresses import nearby_addresses
from hearth.answers.passages.announced import add_prefix, announced, first_item
from hearth.answers.passages.blocks import Block, is_list_item
from hearth.answers.passages.budget import Budget as _Budget
from hearth.answers.passages.prose_sections import (
    ordinary_paragraph,
)
from hearth.answers.passages.ranking import (
    Candidate,
    Evidence,
    Terms,
    choose,
    list_introductions,
    rank,
)


def _add_neighbors(
    budget: _Budget, evidence: Evidence, copies: dict[int, str], context: frozenset[int]
) -> tuple[str, ...]:
    page = budget.page
    frequencies = Counter(block.text for block in page)
    anchors = tuple(budget.chosen)
    shown = set(anchors)
    earlier = []
    for i in anchors:
        if i in context:
            continue
        block = page[i]
        if not evidence.body[i] or block.kind != "prose" or is_list_item(block.text):
            continue
        # Try the continuation first. Take at most one neighbor per direct match, and
        # skip repeated boilerplate even if it happens to be a grammatical sentence.
        for j in (i + 1, i - 1):
            if j < 0 or j >= len(page) or j in shown or evidence.body[j]:
                continue
            neighbor = page[j]
            if (
                neighbor.path != block.path
                or frequencies[neighbor.text] > 1
                or not ordinary_paragraph(neighbor)
            ):
                continue
            if j in copies:
                earlier.append(copies[j])
            elif budget.add(j):
                shown.add(j)
                break
    return tuple(earlier)


@dataclass(frozen=True, slots=True)
class _Topic:
    """Ordinary matches for a query whose reference has already been placed."""

    ranked: list[Candidate]
    evidence: Evidence
    reference: frozenset[str]  # Query terms that are the reference or parts of it.


@dataclass(frozen=True, slots=True)
class _Placement:
    """Blocks placed apart from ranking."""

    context: frozenset[int] = frozenset()  # Shown for context; they take no neighbour.
    # Paragraphs that carry a requested item's number. They answer nothing themselves,
    # so they get their room before the ranked matches and no term counts as answered.
    governing: tuple[int, ...] = ()


def _choose(
    budget: _Budget,
    ranked: list[Candidate],
    evidence: Evidence,
    copies: dict[int, str],
    topic: _Topic | None = None,
    *,
    pinned: tuple[tuple[int, ...], ...] = (),
    placement: _Placement = _Placement(),
) -> tuple[tuple[Block, ...], set[int], tuple[str, ...]]:
    page = budget.page
    omitted: set[int] = set()
    for group in pinned:
        if fresh := tuple(i for i in group if i not in copies):
            budget.add(*fresh)
    reserved = set(budget.chosen)
    for start in placement.governing:
        budget.add(start)
    pinned_indices = {i for group in pinned for i in group}

    def add(indices: tuple[int, ...], *, singleton: bool) -> bool:
        if not budget.add(*indices):
            return False
        if not singleton:
            return True
        for j in announced(page, indices[0]):
            if j in copies or not add_prefix(budget, (j,)):
                break
        return True

    def taker(evidence: Evidence, omitted: set[int]) -> Callable[[Candidate], Terms]:
        def take(candidate: Candidate) -> Terms:
            unit = candidate.unit
            if unit.list_continuation and unit.indices[0] not in budget.chosen:
                first = first_item(page, unit.indices[0])
                if (
                    not first
                    or not copies.keys().isdisjoint(first)
                    or not add_prefix(budget, first)
                ):
                    return frozenset()
            if (
                not copies
                and reserved.isdisjoint(unit.indices)
                and add(unit.indices, singleton=len(unit.indices) == 1)
            ):
                return frozenset(candidate.terms)
            partial = bool(copies) or not reserved.isdisjoint(unit.indices)
            options = (unit.indices, *unit.alternatives) if partial else unit.alternatives
            for piece in options:
                option = tuple(i for i in piece if i not in copies and i not in reserved)
                terms: Terms = frozenset().union(*(evidence.body[i] for i in option))
                if terms and add(option, singleton=len(unit.indices) == 1):
                    if any(
                        evidence.body[i]
                        for i in set(unit.indices).difference(option, copies, reserved)
                    ):
                        omitted.add(unit.indices[0])
                    return terms
            if any(
                i not in copies and i not in reserved and evidence.body[i] for i in unit.indices
            ):
                omitted.add(unit.indices[0])
            return frozenset()

        return take

    answered = frozenset().union(
        *(evidence.body[i] for i in reserved | (copies.keys() & pinned_indices))
    )
    ranked = list_introductions(page, ranked, evidence)
    choose(ranked, evidence.weights, taker(evidence, omitted), answered=answered)
    if topic and budget.chosen:
        # The lines that hold the reference come first. The room left goes to the rest of
        # the question; a passage sharing only fragments of the reference adds nothing.
        shown = set(budget.chosen)
        answered = topic.reference.union(*(topic.evidence.body[i] for i in shown))
        rest = [
            c
            for c in topic.ranked
            if not answered.issuperset(c.terms) and shown.isdisjoint(c.unit.indices)
        ]
        # Passages that do not fit here were never promised; do not report them as omitted.
        choose(rest, topic.evidence.weights, taker(topic.evidence, set()), answered=answered)
    for group in nearby_addresses(page, budget.chosen):
        budget.add(*group)
    earlier = _add_neighbors(budget, evidence, copies, placement.context)
    return tuple(budget.page[i] for i in budget.chosen), omitted, earlier


def _topic(
    page: tuple[Block, ...],
    query: str,
    limit: int,
    copies: dict[int, str],
    required: re.Pattern[str] | None,
) -> _Topic | None:
    if required is None:
        return None
    ranked, evidence = rank(page, query, limit, copies)
    named = " ".join(m[0].casefold() for m in required.finditer(query))
    parts = frozenset(w for c in ranked for w in c.terms if w in named)
    return _Topic(ranked, evidence, parts)
