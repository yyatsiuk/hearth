"""Pure lexical selection of question-relevant Markdown in source order."""

import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, replace
from itertools import chain

from hearth.answers.evidence.section import accepted_reply
from hearth.answers.passages.addresses import nearby_addresses
from hearth.answers.passages.announced import add_prefix, announced, first_item
from hearth.answers.passages.blocks import Block, assemble, blocks, is_list_item
from hearth.answers.passages.budget import Budget as _Budget
from hearth.answers.passages.budget import reading_size
from hearth.answers.passages.citation import passage_question
from hearth.answers.passages.column_runs import column_tables
from hearth.answers.passages.definitions import with_terms
from hearth.answers.passages.directive import missing_default
from hearth.answers.passages.entries import entry_answer, option_entries
from hearth.answers.passages.excerpt import Excerpt, Selection
from hearth.answers.passages.headed import headed_sections, numbered_script_heading
from hearth.answers.passages.history import History, previously_shown
from hearth.answers.passages.hours import hours_lists, with_hours
from hearth.answers.passages.labelled import product_price_history, product_prices
from hearth.answers.passages.latest_rows import dated_pick, dated_question
from hearth.answers.passages.length_bound import asks_length_bound, missing_bound
from hearth.answers.passages.literal import (
    Asked,
    absent_line,
    absent_terms,
    absent_values,
    asked_terms,
    heading_matches,
    other_forms,
    terms_pattern,
)
from hearth.answers.passages.more import matching_sections, other_named_matches, remaining_selectors
from hearth.answers.passages.named_parts import named_parts
from hearth.answers.passages.named_section import named_section
from hearth.answers.passages.numbered_heading import numbered_heading
from hearth.answers.passages.page_map import asks_for_images, without_image_lines
from hearth.answers.passages.place_facts import first_place, place_facts
from hearth.answers.passages.posting_facts import answers, leading_notice, own_part, posting_facts
from hearth.answers.passages.preformatted import prepare_preformatted
from hearth.answers.passages.product_facts import facts_block, product_detail, product_facts
from hearth.answers.passages.prose_sections import (
    example_section,
    ordinary_paragraph,
    strongest_sections,
)
from hearth.answers.passages.quantity_item import quantity_item
from hearth.answers.passages.ranking import (
    Candidate,
    Evidence,
    Terms,
    answering_rows,
    choose,
    competing_passages,
    list_introductions,
    rank,
    supporting_facts,
)
from hearth.answers.passages.repeats import repeated
from hearth.answers.passages.script_opening import Opening
from hearth.answers.passages.scripts import (
    ScriptMatches,
    missing_script_terms,
    question_opening,
    script_passages,
    split_subject_lead,
)
from hearth.answers.passages.spelling import substring_word
from hearth.answers.passages.statute import provision
from hearth.answers.passages.subjects import subject_tables
from hearth.answers.passages.tables import Question, focus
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


def _choose(
    budget: _Budget,
    ranked: list[Candidate],
    evidence: Evidence,
    copies: dict[int, str],
    topic: _Topic | None = None,
    *,
    pinned: tuple[tuple[int, ...], ...] = (),
    context: frozenset[int] = frozenset(),
) -> tuple[tuple[Block, ...], set[int], tuple[str, ...]]:
    page = budget.page
    omitted: set[int] = set()
    for group in pinned:
        if fresh := tuple(i for i in group if i not in copies):
            budget.add(*fresh)
    reserved = set(budget.chosen)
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
    earlier = _add_neighbors(budget, evidence, copies, context)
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


_QUANTITY_ASKED = re.compile(
    r"\b(?:shares?|percent(?:age)?s?|how (?:many|much)|number of|counts?|rates?|averages?|"
    r"median|totals?|amounts?|prices?|costs?|fees?|ratios?|weights?|yields?)\b|%",
    re.I,
)
_DIGIT = re.compile(r"\d")


def focus_or_rank(
    page: tuple[Block, ...],
    query: str,
    limit: int,
    *,
    ranked_page: tuple[Block, ...],
) -> tuple[tuple[Block, ...], tuple[Block, ...]]:
    """Return a focused answer, or the source blocks eligible for passage ranking."""
    focused = focus(page, query, limit)
    if not focused or (
        _QUANTITY_ASKED.search(query) and not any(_DIGIT.search(b.text) for b in focused)
    ):
        # Labels without a single number do not answer a question asking for shares or
        # counts (nber.org w34255: a topic mapping table instead of the figure's shares).
        return (), ranked_page
    focused = supporting_facts(page, focused, query, limit)
    listed = bool(Question.parse(query).listed) and any(b.kind == "table" for b in focused)
    if competing := competing_passages(ranked_page, focused, query, limit, listed=listed):
        return (), competing
    for i in product_prices(page, query):
        price = page[i]
        if any(price.text in block.text.splitlines() for block in focused):
            continue
        trial = tuple(sorted((*focused, price), key=lambda b: b.start))
        if len(assemble(trial)[0]) > limit:
            return (), ranked_page
        focused = trial
    return with_hours(page, focused, query, limit), ranked_page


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


def selection(
    markdown: str,
    query: str,
    max_chars: int,
    *,
    names: dict[int, str] | None = None,
    seen: History | None = None,
) -> Selection:
    if max_chars < 1:
        raise ValueError("max_chars must be positive")
    if statute := provision(markdown, query, max_chars):
        return statute
    original_query = query
    query = compatible(passage_question(query, markdown))
    asked = asked_terms(query)
    absent = missing_script_terms(markdown, query, absent_terms(markdown, asked))
    page = _source_blocks(markdown, query, max_chars) if absent and dated_question(query) else ()
    if page and (pick := dated_pick(page, query, max_chars)):
        # "latest", or "10/19/2026" printed as "10/19" in a "2026-Oct" row, is answered.
        absent = tuple(t for t in absent if t.casefold() not in pick.answered)
    values = absent_values(markdown, query)
    words = word_count(markdown)
    note = absent_line(absent, asked, original_query, words, values, markdown)
    forms, compounds = other_forms(markdown, asked)
    if compounds:
        asked = replace(asked, compounds=compounds)
    if forms:
        # The page prints "Sun" for "Sunday": those passages are the match.
        query = " ".join((query, *forms))
    posting = posting_facts(markdown)
    if posting and answers(posting[0], query):
        # The posting's own facts hold the asked pay, date or place (passage_posting_facts.py).
        chosen, note = _posting_answer(posting, markdown, query, max_chars, names, seen), ""
    elif asked.whole and absent and set(absent) == set(asked.terms):
        # Keep a fitting page whole, including the evidence that the word is absent.
        chosen = unmatched(
            markdown,
            blocks(markdown, max_chars),
            word_count(markdown),
            max_chars,
            seen,
        )
    elif (
        asked.whole
        and any(not t.isascii() for t in asked.terms)
        and (
            group := numbered_script_heading(
                blocks(markdown, max_chars), tuple(t for t in asked.terms if t not in absent)
            )
        )
    ):
        chosen = _focused_selection(group, seen, words, limit=max_chars)
    else:
        chosen = (
            (_led(*posting, markdown, query, max_chars, names, seen) if posting else None)
            or _with_product_facts(markdown, query, max_chars, names, seen)
            or _with_place_facts(markdown, query, max_chars, names, seen)
            or _selection(markdown, query, max_chars, names=names, seen=seen, asked=asked)
        )
    chosen = _recover_printed_value(chosen, markdown, original_query, max_chars, names, seen, asked)
    if note:
        chosen = replace(chosen, excerpt=replace(chosen.excerpt, absent=note))
    notice = leading_notice(markdown)
    if (
        notice
        and notice not in chosen.excerpt.text
        and len(notice) + len(chosen.excerpt.text) + 2 <= max_chars
    ):
        text = f"{notice}\n\n{chosen.excerpt.text}" if chosen.excerpt.text else notice
        chosen = replace(chosen, excerpt=replace(chosen.excerpt, text=text))
    if asks_for_images(query):
        return chosen
    # Photo captions and image links answer nothing a focused read asks for.
    excerpt = chosen.excerpt
    text, removed = without_image_lines(
        excerpt.text, terms_pattern(asked.terms) if asked.whole else None
    )
    if not removed:
        return chosen
    excerpt = replace(excerpt, text=text, shown_words=max(0, excerpt.shown_words - removed))
    return replace(chosen, excerpt=excerpt)


def _with_product_facts(
    markdown: str,
    query: str,
    max_chars: int,
    names: dict[int, str] | None,
    seen: History | None,
) -> Selection | None:
    """On a product page cut to passages, the buyer's facts come first, whatever was asked."""
    if not (facts := product_facts(markdown)):
        return None
    page = blocks(facts.rest, max_chars)
    answer = product_detail(page, query)
    if len(markdown) <= max_chars:
        return (
            _focused_selection(answer, seen, word_count(markdown), limit=max_chars)
            if answer
            else None
        )
    block = facts_block(facts, page)
    room = max_chars - len(block) - 2
    if answer and len(assemble(answer)[0]) <= room:
        chosen = _focused_selection(answer, seen, word_count(markdown), limit=room)
        return _with_lead(block, markdown, chosen)
    return _led(block, facts.rest, markdown, query, max_chars, names, seen)


def _with_place_facts(
    markdown: str,
    query: str,
    max_chars: int,
    names: dict[int, str] | None,
    seen: History | None,
) -> Selection | None:
    """A place page's own facts lead the reply, then the passages for the question."""
    if not (facts := place_facts(markdown)):
        return None
    block, rest = facts
    if len(block) > max_chars // 2:
        block = first_place(block)
    return _led(block, rest, markdown, query, max_chars, names, seen)


_ANSWERED_ROOM = 1000


def _posting_answer(
    posting: tuple[str, str],
    markdown: str,
    query: str,
    max_chars: int,
    names: dict[int, str] | None,
    seen: History | None,
) -> Selection:
    """The block, then the posting's own passages that match, never a map or another job."""
    block, rest = posting
    room = min(max_chars - len(block) - 2, _ANSWERED_ROOM)
    chosen = _selection(own_part(rest), query, room, names=names, seen=seen) if room > 0 else None
    passages = chosen.excerpt.text if chosen and chosen.excerpt.matched else ""
    text = block + (f"\n\n{passages}" if passages else "")
    shown = word_count(block) + (chosen.excerpt.shown_words if passages and chosen else 0)
    excerpt = Excerpt(text, True, shown, word_count(markdown), ())
    own = blocks(block, max(1, len(block)))  # the block is what the reply shows first
    return Selection(excerpt, own + (chosen.visible if passages and chosen else ()))


def _led(
    block: str,
    rest: str,
    markdown: str,
    query: str,
    max_chars: int,
    names: dict[int, str] | None,
    seen: History | None,
) -> Selection | None:
    room = max_chars - len(block) - 2
    if room < len(block):
        return None
    names = remaining_selectors(markdown, rest, names)
    chosen = _selection(rest, query, room, names=names, seen=seen)
    return _with_lead(block, markdown, chosen)


def _with_lead(block: str, markdown: str, chosen: Selection) -> Selection:
    excerpt = chosen.excerpt
    text = block + ("\n\n" + excerpt.text if excerpt.text else "")
    excerpt = replace(
        excerpt,
        text=text,
        shown_words=excerpt.shown_words + word_count(block),
        total_words=word_count(markdown),
    )
    return replace(chosen, excerpt=excerpt)


def _source_blocks(markdown: str, query: str, max_chars: int) -> tuple[Block, ...]:
    return column_tables(product_price_history(blocks(markdown, max_chars), query))


def _selection(
    markdown: str,
    query: str,
    max_chars: int,
    *,
    names: dict[int, str] | None,
    seen: History | None,
    asked: Asked | None = None,
) -> Selection:
    original = _source_blocks(markdown, query, max_chars)
    total = word_count(markdown)
    if pick := dated_pick(original, query, max_chars):
        # The newest rows of a dated table, or the row a full date names
        # (passage_latest_rows.py); the rest of the page is one save_to away.
        chosen = _focused_selection(
            pick.blocks, seen, total, limit=max_chars if pick.updates and seen else None
        )
        if pick.updates:
            return pick.updates.describe(chosen, max_chars)
        if not _bare(chosen.excerpt):
            excerpt = replace(chosen.excerpt, note=pick.note, omitted_rows=pick.omitted)
            return replace(chosen, excerpt=excerpt)
    expanded, required = prepare_preformatted(original, query, max_chars)
    entire = entry_answer(original, query, max_chars) if required is None else ()
    named_records = bool(entire)
    focused, page = (
        (entire, expanded)
        if entire
        else focus_or_rank(original, query, max_chars, ranked_page=expanded)
    )
    if focused and (required is None or required.search(compatible(assemble(focused)[0]))):
        # Asking for the section by its title includes its prose as well as its table.
        if required is None and not entire:
            entire = named_section(original, query, max_chars, exact=True)
        chosen = _focused_selection(
            entire or focused, seen, total, limit=max_chars if entire else None
        )
        if not _bare(chosen.excerpt):
            if entire:
                chosen = other_named_matches(
                    chosen, markdown, original, query, names, seen, records=named_records
                )
            return chosen
        # Never a few labels, or nothing, of a page that was read (flightaware.com,
        # 2026-11-26: "showing 0 of 655 words"). The passages are ranked instead.
        ranked = _ranked(
            _Page(markdown, original, expanded, total), query, max_chars, names, seen, required
        )
        note = f"The focused pick held {chosen.excerpt.shown_words} words; ranked passages instead."
        return replace(ranked, excerpt=replace(ranked.excerpt, note=note))
    asked = asked or asked_terms(query)
    matches = _Page(markdown, original, page, total)
    chosen = _ranked(matches, query, max_chars, names, seen, required, asked)
    # Preserve a reading that already quotes the value for this subject.
    if (
        reading_size(markdown) > max_chars
        and (fact := quantity_item(original, query))
        and fact[-1] not in chosen.visible
        and len(assemble(fact)[0]) <= max_chars
    ):
        answer = _focused_selection(fact, seen, total, limit=max_chars)
        if fact[-1] in answer.visible:
            return answer
    return chosen


@dataclass(frozen=True, slots=True)
class _Page:
    markdown: str
    original: tuple[Block, ...]
    candidates: tuple[Block, ...]  # the blocks eligible for ranking
    total: int
    reserve: tuple[int, ...] = ()


def _recover_printed_value(
    chosen: Selection,
    markdown: str,
    query: str,
    limit: int,
    names: dict[int, str] | None,
    seen: History | None,
    asked: Asked,
) -> Selection:
    if re.search(r"\bdefault\b", query, re.I):
        lookup = missing_default
    elif asks_length_bound(query):
        lookup = missing_bound
    else:
        return chosen
    original = blocks(markdown, limit)
    visible, _ = previously_shown(original, seen)
    reserve = lookup(visible, query, chosen.excerpt.text, limit)
    if not reserve:
        return chosen
    return _ranked(
        _Page(markdown, original, original, chosen.excerpt.total_words, reserve),
        query,
        limit,
        names,
        seen,
        None,
        asked,
    )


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


def select(markdown: str, query: str, max_chars: int) -> Excerpt:
    return selection(markdown, query, max_chars).excerpt
