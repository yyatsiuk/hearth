"""Rank the candidate blocks of a page and build the selection from them."""

import re
from dataclasses import dataclass, replace
from itertools import chain

from hearth.answers.evidence.section import accepted_reply
from hearth.answers.passages.block_choice import _choose, _topic
from hearth.answers.passages.blocks import Block, assemble, blocks
from hearth.answers.passages.budget import Budget as _Budget
from hearth.answers.passages.budget import reading_size
from hearth.answers.passages.definitions import with_terms
from hearth.answers.passages.entries import option_entries
from hearth.answers.passages.excerpt import Excerpt, Selection
from hearth.answers.passages.headed import headed_sections
from hearth.answers.passages.history import History, previously_shown
from hearth.answers.passages.hours import hours_lists
from hearth.answers.passages.labelled import product_prices
from hearth.answers.passages.literal import (
    Asked,
    absent_terms,
    asked_terms,
    heading_matches,
)
from hearth.answers.passages.more import matching_sections, other_named_matches
from hearth.answers.passages.named_parts import named_parts
from hearth.answers.passages.named_section import named_section
from hearth.answers.passages.numbered_heading import numbered_heading
from hearth.answers.passages.prose_sections import (
    example_section,
    strongest_sections,
)
from hearth.answers.passages.ranking import (
    Candidate,
    Evidence,
    answering_rows,
    rank,
)
from hearth.answers.passages.repeats import repeated
from hearth.answers.passages.script_opening import Opening
from hearth.answers.passages.scripts import (
    ScriptMatches,
    question_opening,
    script_passages,
    split_subject_lead,
)
from hearth.answers.passages.spelling import substring_word
from hearth.answers.passages.subjects import subject_tables
from hearth.answers.passages.unmatched import (
    literal_selection,
    page_start,
    unmatched,
    unseen_selection,
)
from hearth.answers.passages.value_items import value_items
from hearth.engine.content import word_count
from hearth.reading.continuation import full_requested
from hearth.text.match_text import compatible


def _phrase_plurals(query: str, markdown: str) -> str:
    # A search for "industrial zone" missed the zoning rule written as "industrial zones".
    # Recover a missing query term without giving an already-matched noun a second vote.
    if '"' in query or "`" in query:
        return query
    pairs = re.findall(r"(?=\b([a-z]{3,})\s+([a-z]{3,})\b)", query.lower())
    if not pairs:
        return query
    page = compatible(markdown).lower()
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


def _bare(excerpt: Excerpt) -> bool:
    """A focused pick that shows no words of the page, only headings or nothing."""
    return not any(
        line.strip() and not line.startswith("#") and not line.startswith("[…")
        for line in excerpt.text.splitlines()
    )


def _focused_selection(
    focused: tuple[Block, ...], seen: History | None, total: int, *, limit: int | None = None
) -> Selection:
    visible, copies = previously_shown(focused, seen)
    fresh = tuple(block for i, block in enumerate(visible) if i not in copies and block.text)
    if limit is not None:
        # Removing a previously quoted paragraph can introduce a longer gap marker.
        # Charge the exact displayed blocks, including the new gaps and their headers.
        budget = _Budget(fresh, limit)
        for i in range(len(fresh)):
            if not budget.add(i):
                break
        fresh = fresh[: len(budget.chosen)]
    text, shown = assemble(fresh)
    rows = sum(b.omitted_records for b in fresh if b.kind == "table")
    items = sum(b.omitted_records for b in fresh if b.kind == "prose")
    return Selection(
        Excerpt(text, True, shown, total, (), rows, items),
        fresh,
        tuple(dict.fromkeys(copies.values())),
    )


@dataclass(frozen=True, slots=True)
class _Page:
    markdown: str
    original: tuple[Block, ...]
    candidates: tuple[Block, ...]  # the blocks eligible for ranking
    total: int
    reserve: tuple[int, ...] = ()


def _numbered_entry(page: tuple[Block, ...], query: str, limit: int) -> tuple[tuple[int, ...], ...]:
    entry = numbered_heading(page, query)
    if entry is None:
        return ()
    group = tuple(i for i, block in enumerate(page) if entry in block.path)
    return (group,) if _Budget(page, limit).add(*group) else ()


def _named_selection(
    source: _Page,
    query: str,
    limit: int,
    names: dict[int, str] | None,
    seen: History | None,
    *,
    exact: bool,
) -> Selection | None:
    group = named_section(source.original, query, limit, exact=exact)
    if not group:
        return None
    chosen = _focused_selection(group, seen, source.total, limit=limit)
    if _bare(chosen.excerpt):
        return None
    return other_named_matches(chosen, source.markdown, source.original, query, names, seen)


def _strongest_selection(
    source: _Page,
    page: tuple[Block, ...],
    ranked: list[Candidate],
    evidence: Evidence,
    limit: int,
    seen: History | None,
    names: dict[int, str] | None,
) -> Selection | None:
    group, omitted_sections = strongest_sections(page, ranked, evidence)
    if not group:
        return None
    chosen = _focused_selection(group, seen, source.total, limit=limit)
    skipped = (c.unit.indices[0] for c in ranked if c.section in omitted_sections)
    more, count = matching_sections(source.markdown, page, chosen.visible, skipped, names)
    return replace(chosen, excerpt=replace(chosen.excerpt, more=more, more_sections=count))


type _Groups = tuple[tuple[int, ...], ...]


def _rank_inputs(
    source: _Page,
    query: str,
    max_chars: int,
    seen: History | None,
    required: re.Pattern[str] | None,
) -> tuple[tuple[Block, ...], dict[int, str], _Groups, _Groups, Opening]:
    if source.reserve:
        page, copies = previously_shown(source.original, seen)
        return page, copies, (source.reserve,), (), Opening()
    # A table larger than the budget can never be shown whole. Its rows compete one by
    # one, each under the table's column headings.
    candidates = (
        with_terms(source.candidates, query)
        if reading_size(source.markdown) > max_chars
        else source.candidates
    )
    opening = Opening()
    if required is None:
        candidates, opening = question_opening(candidates, query, max_chars)
    page = answering_rows(split_subject_lead(candidates, query, max_chars), query, max_chars)
    page, copies = previously_shown(page, seen)
    page, subjects = subject_tables(page, query, max_chars)
    page, records = value_items(page, query, max_chars)
    priority = _numbered_entry(page, query, max_chars) if required is None else ()
    return page, copies, priority, subjects + records, opening


def _distinct_matches(
    ranked: list[Candidate], asked: Asked | None, common: frozenset[str]
) -> tuple[list[Candidate], Asked | None]:
    """A common script word cannot re-admit the same passage through ordinary ranking."""
    if common:
        ranked = [c for c in ranked if not common.issuperset(c.terms)]
        if asked:
            asked = replace(asked, terms=tuple(t for t in asked.terms if t not in common))
    return ranked, asked


def _ranked(
    source: _Page,
    query: str,
    max_chars: int,
    names: dict[int, str] | None,
    seen: History | None,
    required: re.Pattern[str] | None,
    asked: Asked | None = None,
) -> Selection:
    markdown, original, total = source.markdown, source.original, source.total
    page, copies, priority, table_groups, opening = _rank_inputs(
        source, query, max_chars, seen, required
    )
    scripts = script_passages(page, query) if required is None else ScriptMatches()
    shared = opening.rank(page, scripts.groups)
    pinned = (
        priority
        + shared
        + tuple((i,) for i in product_prices(page, query))
        + hours_lists(page, query, max_chars)
        + table_groups
        + named_parts(page, query, max_chars)
        + headed_sections(page, query, max_chars, common=scripts.common)
    )
    if (
        required is None
        and not priority
        and (named := _named_selection(source, query, max_chars, names, seen, exact=bool(pinned)))
    ):
        return named
    if required is None and reading_size(markdown) > max_chars:
        pinned += option_entries(page, query)
    if asked and asked.compounds:
        # A printed alternative can rank a passage but adds no requested word to its title.
        query = " ".join((query, *asked.compounds))
    query = _phrase_plurals(query, markdown)
    ranked, evidence = rank(page, query, max_chars, copies, required=required, phrases=True)
    if required is not None and not ranked:
        # Every line holding the reference was already shown in this conversation.
        required = None
        ranked, evidence = rank(page, query, max_chars, copies, phrases=True)
    ranked, asked = _distinct_matches(ranked, asked, scripts.common)
    # A second copy of the page's own text is never shown (passage_repeats.py).
    repeats = repeated(page)
    if repeats:
        pinned = tuple(g for group in pinned if (g := tuple(i for i in group if i not in repeats)))
        ranked = [c for c in ranked if not repeats.issuperset(c.unit.indices)]
    matched = bool(ranked or pinned)
    # The word is there, only where ranking does not look (a caption, a heading).
    found = literal_selection(original, asked, total, max_chars) if not matched and asked else None
    if found:
        return found
    if reading_size(markdown) <= max_chars and not (
        ranked
        and asked
        and (asked.compounds or substring_word(query))
        and absent_terms(markdown, asked)
    ):
        strong = (
            None
            if pinned or required or copies or full_requested()
            else _strongest_selection(source, page, ranked, evidence, max_chars, seen, names)
        )
        # A partial match inside a printed run (시간표 in 열차시간표) identifies its passage.
        # The whole page includes its headings. A timetable can name the station only
        # there and give just clock times in the body, leaving no passage to rank.
        heading_query = " ".join(asked.terms) if asked and scripts.common else query
        matched = matched or heading_matches(original, heading_query, asked or asked_terms(query))
        return strong or unseen_selection(
            Excerpt(markdown, matched, total, total, ()), page, copies, max_chars
        )
    if (
        not copies
        and required is None
        and (response := accepted_reply(page, query))
        and _Budget(page, max_chars).add(*response)
    ):
        pinned = (response, *pinned)
        matched = True
    if not matched:
        return unmatched(markdown, original, total, max_chars, seen, whole=False)
    # A shared run establishes rank. Its accompanying worked example still gets the room left.
    if ranked and not (copies or required) and set(pinned).issubset(shared):
        pinned += example_section(page, ranked[0])
    visible, omitted, neighbors_seen = _choose(
        _Budget(page, max_chars, repeats),
        ranked,
        evidence,
        copies,
        _topic(page, query, max_chars, copies, required),
        pinned=pinned,
        context=frozenset(i for (i,) in set(shared).difference(scripts.groups))
        if opening.lead or opening.box
        else frozenset(),
    )
    delivered = set(visible)
    shared_left = [
        i for (i,) in shared if page[i] not in delivered and i not in repeats and i not in copies
    ]
    if not visible and shared_left:
        # A long run without spaces or a fenced example may be one indivisible block.
        body = assemble((page[shared_left[0]],))[0]
        text, _ = page_start(body, blocks(body, max_chars), max_chars)
        excerpt = Excerpt(
            text,
            True,
            word_count(text),
            total,
            (),
            clipped=True,
            budget_limited=True,
            note="The matching passage exceeds the budget. Showing its start.",
        )
        return Selection(excerpt, blocks(text, max_chars))
    eligible = (
        i
        for c in ranked
        if c.unit.indices[0] in omitted
        for i in c.unit.indices
        if evidence.body[i] and i not in repeats and i not in copies
    )
    more, count = matching_sections(
        markdown, page, visible, chain(eligible, shared_left), names, partial=True
    )
    ranked_copies = (copies[i] for c in ranked for i in c.unit.indices if i in copies)
    reserved_copies = (copies[i] for group in pinned for i in group if i in copies)
    earlier = tuple(dict.fromkeys(chain(ranked_copies, reserved_copies, neighbors_seen)))
    text, shown = assemble(visible)
    left = sum(b.omitted_records for b in visible if b.kind == "prose")
    excerpt = Excerpt(
        text,
        True,
        shown,
        total,
        more,
        omitted_items=left,
        budget_limited=bool(omitted or shared_left),
        more_sections=count,
        note=(
            "Only common wording matched. Showing the article opening for context."
            if scripts.common_only
            and not scripts.groups
            and not ranked
            and (opening.lead or opening.box)
            else ""
        ),
    )
    return Selection(excerpt, visible, earlier)
