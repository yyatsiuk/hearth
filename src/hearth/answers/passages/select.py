"""Pure lexical selection of question-relevant Markdown in source order."""

import re
from dataclasses import replace

from hearth.answers.passages import entries
from hearth.answers.passages.blocks import Block, assemble, blocks
from hearth.answers.passages.budget import reading_size
from hearth.answers.passages.citation import passage_question
from hearth.answers.passages.column_runs import column_tables
from hearth.answers.passages.complete_rows import complete_tables
from hearth.answers.passages.directive import missing_default
from hearth.answers.passages.entries import entry_answer
from hearth.answers.passages.excerpt import Excerpt, Selection
from hearth.answers.passages.headed import numbered_script_heading
from hearth.answers.passages.history import History, previously_shown
from hearth.answers.passages.hours import with_hours
from hearth.answers.passages.labelled import product_price_history, product_prices
from hearth.answers.passages.latest_rows import dated_pick, dated_question
from hearth.answers.passages.length_bound import asks_length_bound, missing_bound
from hearth.answers.passages.literal import (
    Asked,
    absent_line,
    absent_terms,
    absent_values,
    asked_terms,
    other_forms,
    terms_matcher,
)
from hearth.answers.passages.more import other_named_matches, remaining_selectors, supplement
from hearth.answers.passages.named_section import named_section
from hearth.answers.passages.numbered_heading import scoped_release
from hearth.answers.passages.page_map import MAP_CHARS, asks_for_images, without_image_lines
from hearth.answers.passages.place_facts import first_place, place_facts
from hearth.answers.passages.posting_facts import answers, leading_notice, own_part, posting_facts
from hearth.answers.passages.preformatted import prepare_preformatted
from hearth.answers.passages.product_facts import facts_block, product_detail, product_facts
from hearth.answers.passages.quantity_item import quantity_item
from hearth.answers.passages.ranked_select import _bare, _focused_selection, _Page, _ranked
from hearth.answers.passages.ranking import competing_passages, supporting_facts
from hearth.answers.passages.scripts import missing_script_terms
from hearth.answers.passages.spelling import has_attached_number
from hearth.answers.passages.statute import provision
from hearth.answers.passages.subjects import missed_field
from hearth.answers.passages.table_named_reply import with_named_rows
from hearth.answers.passages.tables import Question, focus
from hearth.answers.passages.unmatched import unmatched
from hearth.engine.content import has_cjk, word_count
from hearth.reply_memo import one_reply, per_reply
from hearth.text.match_text import compatible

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


@one_reply()
def selection(
    markdown: str,
    query: str,
    max_chars: int,
    *,
    names: dict[int, str] | None = None,
    seen: History | None = None,
    use_miss_budget: bool = False,
) -> Selection:
    if max_chars < 1:
        raise ValueError("max_chars must be positive")
    if statute := provision(markdown, query, max_chars):
        return statute
    chosen, asked, matching_query, note = _question_passages(
        markdown, query, max_chars, names, seen
    )
    chosen = _recover_printed_value(chosen, markdown, query, max_chars, names, seen, asked)
    if any(b.kind == "table" for b in chosen.visible):
        page = _source_blocks(markdown, matching_query, max_chars)
        chosen = complete_tables(chosen, page, matching_query, max_chars)
    if (
        use_miss_budget
        and max_chars > MAP_CHARS
        and not chosen.excerpt.matched
        and chosen.excerpt.next_offset is not None
    ):
        # A caller-sized index or opening may use all the room left for this page.
        chosen = unmatched(
            markdown,
            blocks(markdown, max_chars),
            chosen.excerpt.total_words,
            max_chars,
            seen,
            whole=False,
            preview_chars=max_chars,
        )
    if note:
        chosen = replace(chosen, excerpt=replace(chosen.excerpt, absent=note))
    chosen = with_named_rows(chosen, markdown, matching_query, max_chars, seen)
    notice = leading_notice(markdown)
    if (
        notice
        and notice not in chosen.excerpt.text
        and len(notice) + len(chosen.excerpt.text) + 2 <= max_chars
    ):
        text = f"{notice}\n\n{chosen.excerpt.text}" if chosen.excerpt.text else notice
        chosen = replace(chosen, excerpt=replace(chosen.excerpt, text=text))
    if asks_for_images(matching_query):
        return chosen
    # Photo captions and image links answer nothing a focused read asks for.
    excerpt = chosen.excerpt
    text, removed = without_image_lines(
        excerpt.text, terms_matcher(asked.terms, group_numbers=True) if asked.whole else None
    )
    if not removed:
        return chosen
    excerpt = replace(excerpt, text=text, shown_words=max(0, excerpt.shown_words - removed))
    return replace(chosen, excerpt=excerpt)


def _question_passages(
    markdown: str,
    original_query: str,
    max_chars: int,
    names: dict[int, str] | None,
    seen: History | None,
) -> tuple[Selection, Asked, str, str]:
    query = compatible(passage_question(original_query, markdown))
    # Keep the existing missing-word notice for a mixed query on a page without CJK.
    asked = asked_terms(query, attached=not has_attached_number(query) or has_cjk(markdown))
    absent = missing_script_terms(markdown, query, absent_terms(markdown, asked))
    page = _source_blocks(markdown, query, max_chars) if absent and dated_question(query) else ()
    if page and (pick := dated_pick(page, query, max_chars)):
        # "latest", or "10/19/2026" printed as "10/19" in a "2026-Oct" row, is answered.
        absent = tuple(t for t in absent if t.casefold() not in pick.answered)
    values = absent_values(markdown, query)
    words = _page_words(markdown)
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
        chosen = unmatched(markdown, blocks(markdown, max_chars), words, max_chars, seen)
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
    return chosen, asked, query, note


def _document_positions(parts: tuple[Block, ...], start: int) -> tuple[Block, ...]:
    """Source character positions for passages selected after a leading facts block."""
    return tuple(replace(part, start=start + part.start) for part in parts)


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
    answer = _document_positions(product_detail(page, query), len(markdown) - len(facts.rest))
    if len(markdown) <= max_chars:
        return (
            _focused_selection(answer, seen, _page_words(markdown), limit=max_chars)
            if answer
            else None
        )
    block = facts_block(facts, page)
    room = max_chars - len(block) - 2
    if answer and len(assemble(answer)[0]) <= room:
        chosen = _focused_selection(answer, seen, _page_words(markdown), limit=room)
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
    excerpt = Excerpt(text, True, shown, _page_words(markdown), ())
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
    start = len(markdown) - len(rest)
    chosen = replace(chosen, visible=_document_positions(chosen.visible, start))
    if chosen.excerpt.next_offset:
        offset = start + chosen.excerpt.next_offset
        chosen = replace(chosen, excerpt=replace(chosen.excerpt, next_offset=offset))
    return _with_lead(block, markdown, chosen)


def _with_lead(block: str, markdown: str, chosen: Selection) -> Selection:
    excerpt = chosen.excerpt
    text = block + ("\n\n" + excerpt.text if excerpt.text else "")
    excerpt = replace(
        excerpt,
        text=text,
        shown_words=excerpt.shown_words + word_count(block),
        total_words=_page_words(markdown),
    )
    return replace(chosen, excerpt=excerpt)


@per_reply
def _page_words(markdown: str) -> int:
    """The whole page's word count, which every selection from it states."""
    return word_count(markdown)


def _source_blocks(markdown: str, query: str, max_chars: int) -> tuple[Block, ...]:
    return column_tables(product_price_history(blocks(markdown, max_chars), query))


def _compact_selection(
    source: _Page,
    query: str,
    max_chars: int,
    names: dict[int, str] | None,
    seen: History | None,
    required: re.Pattern[str] | None,
) -> tuple[Selection | None, tuple[Block, ...]]:
    original, expanded = source.original, source.candidates
    records = []
    entire: tuple[Block, ...] = ()
    if required is None:
        bounds = entries.headed_ranges(original)
        records = entries.named_ranges(original, query, bounds)
        entire = entry_answer(original, records, max_chars)
        if not entire:
            records = []
            entire = entries.linked_or_priced_entries(original, query, bounds, max_chars)
    focused, page = (
        (entire, expanded)
        if entire
        else focus_or_rank(original, query, max_chars, ranked_page=expanded)
    )
    if not focused or (required and not required.search(compatible(assemble(focused)[0]))):
        return None, page
    named_records = bool(entire)
    # Asking for the section by its title includes its prose as well as its table.
    if required is None and not entire:
        entire = named_section(original, query, max_chars, exact=True)
    chosen = _focused_selection(
        entire or focused, seen, source.total, limit=max_chars if entire else None
    )
    if not _bare(chosen.excerpt):
        if records:
            groups = tuple((name, original[i:j]) for name, i, j in records)
            chosen = supplement(chosen, expanded, groups, query, max_chars, seen)
        if entire:
            chosen = other_named_matches(
                chosen, source.markdown, original, query, names, seen, records=named_records
            )
        return chosen, page
    # Never a few labels, or nothing, of a page that was read (flightaware.com,
    # 2026-11-26: "showing 0 of 655 words"). The passages are ranked instead.
    ranked = _ranked(source, query, max_chars, names, seen, required)
    note = f"The focused pick held {chosen.excerpt.shown_words} words; ranked passages instead."
    return replace(ranked, excerpt=replace(ranked.excerpt, note=note)), page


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
    total = _page_words(markdown)
    if reading_size(markdown) > max_chars:
        original = scoped_release(original, query)
    if pick := dated_pick(original, query, max_chars):
        # A date can identify a row directly or the current state of an update log.
        dated = _focused_selection(
            pick.blocks, seen, total, limit=max_chars if pick.updates and seen else None
        )
        if pick.updates:
            return pick.updates.describe(dated, max_chars)
        if not _bare(dated.excerpt):
            excerpt = replace(dated.excerpt, note=pick.note, omitted_rows=pick.omitted)
            return replace(dated, excerpt=excerpt)
    expanded, required = prepare_preformatted(original, query, max_chars)
    source = _Page(markdown, original, expanded, total)
    chosen, page = _compact_selection(source, query, max_chars, names, seen, required)
    if chosen is None:
        asked = asked or asked_terms(query)
        matches = replace(source, candidates=page)
        chosen = _ranked(matches, query, max_chars, names, seen, required, asked)
        if (
            reading_size(markdown) > max_chars
            and (fact := quantity_item(original, query))
            and fact[-1] not in chosen.visible
            and len(assemble(fact)[0]) <= max_chars
        ):
            answer = _focused_selection(fact, seen, total, limit=max_chars)
            if fact[-1] in answer.visible:
                return answer
    if required is None and (row := missed_field(original, query, max_chars, chosen)):
        answer = _focused_selection(row, seen, total)
        return answer if answer.visible else chosen
    return chosen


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


def select(markdown: str, query: str, max_chars: int) -> Excerpt:
    return selection(markdown, query, max_chars).excerpt
