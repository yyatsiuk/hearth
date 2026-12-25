"""Rank the candidate blocks of a page and build the selection from them."""

import re
from dataclasses import dataclass, replace
from itertools import chain

from hearth.answers.passages.accepted import accepted_reply
from hearth.answers.passages.block_choice import _choose, _Placement, _topic
from hearth.answers.passages.blocks import Block, assemble, blocks, prefix
from hearth.answers.passages.budget import Budget as _Budget
from hearth.answers.passages.budget import reading_size
from hearth.answers.passages.definitions import with_terms
from hearth.answers.passages.entries import option_entries
from hearth.answers.passages.excerpt import Excerpt, Selection
from hearth.answers.passages.following import following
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
from hearth.answers.passages.literal_window import around_name
from hearth.answers.passages.more import matching_sections, other_named_matches
from hearth.answers.passages.named_parts import named_parts
from hearth.answers.passages.named_section import named_section
from hearth.answers.passages.numbered_heading import numbered_heading, release_span
from hearth.answers.passages.numbered_items import governing_starts
from hearth.answers.passages.prose_sections import (
    example_section,
    strongest_sections,
)
from hearth.answers.passages.quantity_item import stated_quantity
from hearth.answers.passages.quoted import quoted_groups
from hearth.answers.passages.ranked_matches import (
    body_matches,
    equation_groups,
    ranked_matches,
    ranking_query,
    unique_matches,
)
from hearth.answers.passages.ranking import (
    Candidate,
    Evidence,
    answering_rows,
    rank,
)
from hearth.answers.passages.script_opening import Opening
from hearth.answers.passages.scripts import (
    ScriptMatches,
    question_opening,
    script_passages,
    split_subject_lead,
)
from hearth.answers.passages.spelling import GROUPED_AMOUNT_WITH_UNIT, substring_word
from hearth.answers.passages.subjects import subject_tables
from hearth.answers.passages.table_under_note import rows_under_note
from hearth.answers.passages.unmatched import (
    literal_selection,
    page_start,
    unmatched,
    unseen_selection,
)
from hearth.answers.passages.value_items import value_items
from hearth.engine.content import word_count
from hearth.reading.continuation import full_requested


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
        span = release_span(page, query)
        if span is None:
            return ()
        start, end = span
        group_page = page[start:end]
        ranked, _ = rank(group_page, query, limit, {})
        return (tuple(start + i for i in ranked[0].unit.indices),) if ranked else ()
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
    # A date heading and its caption line ("Weekend Chart") name the chart under them.
    chosen = _focused_selection(
        following(source.original, group, limit), seen, source.total, limit=limit
    )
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


@dataclass(frozen=True, slots=True)
class _RankInputs:
    source: _Page
    max_chars: int
    names: dict[int, str] | None
    seen: History | None
    page: tuple[Block, ...]
    copies: dict[int, str]
    priority: _Groups
    table_groups: _Groups
    opening: Opening
    scripts: ScriptMatches
    shared: _Groups


def _ranked_page(
    source: _Page,
    query: str,
    max_chars: int,
    names: dict[int, str] | None,
    seen: History | None,
    required: re.Pattern[str] | None,
) -> _RankInputs:
    page, copies, priority, table_groups, opening = _rank_inputs(
        source, query, max_chars, seen, required
    )
    scripts = script_passages(page, query) if required is None else ScriptMatches()
    shared = opening.rank(page, scripts.groups)
    return _RankInputs(
        source=source,
        max_chars=max_chars,
        names=names,
        seen=seen,
        page=page,
        copies=copies,
        priority=priority,
        table_groups=table_groups,
        opening=opening,
        scripts=scripts,
        shared=shared,
    )


def _pinned_groups(facts: _RankInputs, query: str) -> _Groups:
    return (
        facts.priority
        + equation_groups(facts.page, query)
        + stated_quantity(facts.page, query)
        + facts.shared
        + tuple((i,) for i in product_prices(facts.page, query))
        + hours_lists(facts.page, query, facts.max_chars)
        + facts.table_groups
        + named_parts(facts.page, query, facts.max_chars)
        + headed_sections(facts.page, query, facts.max_chars, common=facts.scripts.common)
    )


type _Ranking = tuple[list[Candidate], Evidence]
type _Chosen = tuple[tuple[Block, ...], set[int], tuple[str, ...]]


def _whole_selection(
    facts: _RankInputs,
    query: str,
    asked: Asked | None,
    required: re.Pattern[str] | None,
    ranking: _Ranking,
    pinned: _Groups,
    matched: bool,
) -> Selection | None:
    ranked, evidence = ranking
    markdown, original, total = facts.source.markdown, facts.source.original, facts.source.total
    # A complete grouped price identifies its own passage even when the whole page fits.
    if ranked and GROUPED_AMOUNT_WITH_UNIT.fullmatch(query.strip(' "“”')) and not full_requested():
        return None
    if reading_size(markdown) <= facts.max_chars and not (
        ranked
        and asked
        and (asked.compounds or substring_word(query))
        and absent_terms(markdown, asked)
    ):
        strong = (
            None
            if pinned or required or facts.copies or full_requested()
            else _strongest_selection(
                facts.source, facts.page, ranked, evidence, facts.max_chars, facts.seen, facts.names
            )
        )
        # A partial match inside a printed run (시간표 in 열차시간표) identifies its passage.
        # The whole page includes its headings. A timetable can name the station only
        # there and give just clock times in the body, leaving no passage to rank.
        heading_query = " ".join(asked.terms) if asked and facts.scripts.common else query
        matched = matched or heading_matches(original, heading_query, asked or asked_terms(query))
        return strong or unseen_selection(
            Excerpt(markdown, matched, total, total, ()), facts.page, facts.copies, facts.max_chars
        )
    return None


def _accepted_groups(
    facts: _RankInputs,
    query: str,
    required: re.Pattern[str] | None,
    pinned: _Groups,
    matched: bool,
) -> tuple[_Groups, bool]:
    if (
        not facts.copies
        and required is None
        and (response := accepted_reply(facts.page, query))
        and _Budget(facts.page, facts.max_chars).add(*response)
    ):
        pinned = (response, *pinned)
        matched = True
    return pinned, matched


def _budget_choice(
    facts: _RankInputs,
    query: str,
    required: re.Pattern[str] | None,
    ranking: _Ranking,
    pinned: _Groups,
    repeats: frozenset[int],
) -> tuple[_Chosen, _Groups, list[int]]:
    ranked, evidence = ranking
    page, copies, shared = facts.page, facts.copies, facts.shared
    # A shared run establishes rank. Its accompanying worked example still gets the room left.
    if ranked and not (copies or required) and set(pinned).issubset(shared):
        pinned += example_section(page, ranked[0])
    if ranked and not (copies or required):
        pinned += rows_under_note(page, ranked[0], facts.max_chars)
    topic = _topic(page, query, facts.max_chars, copies, required)
    context = (
        frozenset(i for (i,) in set(shared).difference(facts.scripts.groups))
        if facts.opening.lead or facts.opening.box
        else frozenset()
    )

    def fill(governing: tuple[int, ...]) -> tuple[_Budget, _Chosen]:
        budget = _Budget(page, facts.max_chars, repeats)
        picked = _choose(
            budget,
            ranked,
            evidence,
            copies,
            topic,
            pinned=pinned,
            placement=_Placement(context, governing),
        )
        return budget, picked

    budget, chosen = fill(())
    # A shown paragraph of a requested numbered item is read with the paragraph that
    # carries its number. Fill again with that paragraph placed first, and keep the
    # result only if every paragraph that needed it is still shown.
    if governed := governing_starts(page, query, tuple(budget.chosen), copies, facts.max_chars):
        retry, again = fill(tuple(g.start for g in governed))
        kept = set(retry.chosen)
        original_terms = {term for i in budget.chosen for term in evidence.body[i]}
        retry_terms = {term for i in kept for term in evidence.body[i]}
        if original_terms <= retry_terms and all(
            g.start in kept and kept.issuperset(g.anchors) for g in governed
        ):
            chosen = again
    visible, omitted, neighbors_seen = chosen
    delivered = set(visible)
    shared_left = [
        i for (i,) in shared if page[i] not in delivered and i not in repeats and i not in copies
    ]
    return (visible, omitted, neighbors_seen), pinned, shared_left


def _cut_block(block: Block, room: int) -> Block:
    """The start of a block that is longer than the room, cut at a space when it has one."""
    text = block.text[: max(1, room)]
    space = text.rfind(" ")
    if space > len(text) // 2 and len(block.text) > len(text):
        text = text[:space]
    return replace(block, text=text, source=text, words=word_count(text), linked_text="")


def _clipped(
    text: str, shown: int, facts: _RankInputs, window: tuple[int, int] | None = None
) -> Excerpt:
    where = "the exact match in context" if window else "its start"
    return Excerpt(
        text,
        True,
        shown,
        facts.source.total,
        (),
        clipped=True,
        budget_limited=True,
        note=f"The matching passage exceeds the budget. Showing {where}.",
        window=window,
    )


def _indivisible_selection(
    facts: _RankInputs,
    visible: tuple[Block, ...],
    shared_left: list[int],
    ranked: list[Candidate],
    question: str,
) -> Selection | None:
    if visible:
        return None
    if shared_left:
        # A long run without spaces or a fenced example may be one indivisible block.
        body = assemble((facts.page[shared_left[0]],))[0]
        text, _ = page_start(body, blocks(body, facts.max_chars), facts.max_chars)
        return Selection(_clipped(text, word_count(text), facts), blocks(text, facts.max_chars))
    if not ranked:
        return None
    # The best match is one line longer than the room (a minified JSON body): show its
    # start in place, so the reply can say where it goes on. A name the question writes
    # exactly, once, further in is shown in its own context instead.
    block = facts.page[ranked[0].unit.indices[0]]
    room = facts.max_chars - len(prefix(None, block))
    # A code block or table too large for the room is offered as a section to read instead.
    if block.kind != "prose" or not block.text or room <= 0 or len(block.text) <= room:
        return None
    cut = _cut_block(block, room)
    named = around_name(block, facts.source.markdown, question, room, len(cut.text))
    shown_block = named or cut
    text, shown = assemble((shown_block,))
    window = (shown_block.start, shown_block.start + len(shown_block.text)) if named else None
    return Selection(_clipped(text, shown, facts, window), (shown_block,))


def _final_excerpt(
    facts: _RankInputs,
    ranking: _Ranking,
    chosen: _Chosen,
    pinned: _Groups,
    repeats: frozenset[int],
    shared_left: list[int],
) -> Selection:
    ranked, evidence = ranking
    visible, omitted, neighbors_seen = chosen
    copies = facts.copies
    markdown, page, names = facts.source.markdown, facts.page, facts.names
    visible = following(page, visible, facts.max_chars)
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
        facts.source.total,
        more,
        omitted_items=left,
        budget_limited=bool(omitted or shared_left),
        more_sections=count,
        note=(
            "Only common wording matched. Showing the article opening for context."
            if facts.scripts.common_only
            and not facts.scripts.groups
            and not ranked
            and (facts.opening.lead or facts.opening.box)
            else ""
        ),
    )
    return Selection(excerpt, visible, earlier)


def _named_or_lead(
    facts: _RankInputs, query: str, quoted: _Groups, exact: bool
) -> tuple[Selection | None, _Groups]:
    """The named section when it ends the search, else its blocks to place before the rest.

    A named section without the text the question quotes is not the whole answer: it is
    shown beside that text, and the next best passages fill the room left.
    """
    source = facts.source
    named = _named_selection(source, query, facts.max_chars, facts.names, facts.seen, exact=exact)
    if named is None:
        return None, ()
    shown = {block.start for block in named.visible}
    if all(facts.page[i].start in shown for group in quoted for i in group):
        return named, ()
    return None, tuple((i,) for i, block in enumerate(facts.page) if block.start in shown)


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
    facts = _ranked_page(source, query, max_chars, names, seen, required)
    pinned = _pinned_groups(facts, query)
    quoted = quoted_groups(facts.page, query) if required is None else ()
    lead: _Groups = ()
    if required is None and not facts.priority:
        named, lead = _named_or_lead(facts, query, quoted, bool(pinned))
        if named:
            return named
    if required is None and reading_size(markdown) > max_chars:
        pinned += option_entries(facts.page, query)
    # The quotation points at one place, so it is placed before anything else.
    pinned = quoted + lead + pinned
    question = query
    query = ranking_query(query, asked, markdown)
    ranked, evidence, required, asked = ranked_matches(
        facts.page, query, max_chars, facts.copies, required, asked, facts.scripts.common
    )
    ranked, pinned, repeats = unique_matches(facts.page, ranked, pinned)
    ranked = body_matches(facts.page, ranked, evidence, question)
    ranking = ranked, evidence
    matched = bool(ranked or pinned)
    # The word is there, only where ranking does not look (a caption, a heading).
    found = literal_selection(original, asked, total, max_chars) if not matched and asked else None
    if found:
        return found
    if whole := _whole_selection(facts, query, asked, required, ranking, pinned, matched):
        return whole
    pinned, matched = _accepted_groups(facts, query, required, pinned, matched)
    if not matched:
        return unmatched(markdown, original, total, max_chars, seen, whole=False)
    chosen, pinned, shared_left = _budget_choice(facts, query, required, ranking, pinned, repeats)
    if clipped := _indivisible_selection(facts, chosen[0], shared_left, ranked, question):
        return clipped
    return _final_excerpt(facts, ranking, chosen, pinned, repeats, shared_left)
