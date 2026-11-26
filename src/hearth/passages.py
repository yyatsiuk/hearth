"""Pure lexical selection of question-relevant Markdown in source order."""

import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, replace
from itertools import chain

from hearth.paging import page_end
from hearth.passage_addresses import nearby_addresses
from hearth.passage_blocks import Block, assemble, blocks, is_list_item
from hearth.passage_budget import Budget as _Budget
from hearth.passage_history import History, previously_shown
from hearth.passage_hours import hours_lists, with_hours
from hearth.passage_literal import (
    Asked,
    absent_line,
    absent_terms,
    asked_terms,
    literal_blocks,
    terms_pattern,
)
from hearth.passage_page_map import MAP_CHARS, asks_for_images, page_map, without_image_lines
from hearth.passage_place_facts import first_place, place_facts
from hearth.passage_preformatted import prepare_preformatted
from hearth.passage_product_facts import facts_block, product_facts
from hearth.passage_ranking import (
    Candidate,
    Evidence,
    Terms,
    answering_rows,
    choose,
    competing_passages,
    rank,
    supporting_facts,
)
from hearth.passage_records import product_price_history, product_prices
from hearth.passage_tables import Question, focus
from hearth.sections import fence_after_line, section_names


@dataclass(frozen=True, slots=True)
class Excerpt:
    text: str
    matched: bool
    shown_words: int
    total_words: int
    more: tuple[str, ...]
    omitted_rows: int = 0
    omitted_items: int = 0
    outline: bool = False  # nothing matched: the text maps the page's headings
    absent: str = ""  # what the text read does not contain, of the words a question names


@dataclass(frozen=True, slots=True)
class Selection:
    excerpt: Excerpt
    visible: tuple[Block, ...]
    earlier: tuple[str, ...] = ()


_LINKS = re.compile(r"!?\[[^\]\n]*\](?:\([^()\n]*\)|\[[^\]\n]*\])?|https?://\S+")
_WORD = re.compile(r"[^\W\d_]+")


def _ordinary_paragraph(block: Block) -> bool:
    if block.kind != "prose" or is_list_item(block.text) or block.words < 3:
        return False
    # A link label can look like a complete sentence. Require prose outside the links.
    prose = _LINKS.sub("", block.text).rstrip().rstrip("\"'\u2019\u201d)]*_")
    return prose.endswith((".", "?", "!")) and len(_WORD.findall(prose)) >= 3


def _add_neighbors(budget: _Budget, evidence: Evidence, copies: dict[int, str]) -> tuple[str, ...]:
    page = budget.page
    frequencies = Counter(block.text for block in page)
    anchors = tuple(budget.chosen)
    shown = set(anchors)
    earlier = []
    for i in anchors:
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
                or not _ordinary_paragraph(neighbor)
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
    page: tuple[Block, ...],
    ranked: list[Candidate],
    evidence: Evidence,
    limit: int,
    copies: dict[int, str],
    topic: _Topic | None = None,
    *,
    pinned: tuple[tuple[int, ...], ...] = (),
) -> tuple[list[int], set[int], tuple[str, ...]]:
    budget = _Budget(page, limit)
    omitted: set[int] = set()
    for group in pinned:
        if fresh := tuple(i for i in group if i not in copies):
            budget.add(*fresh)
    reserved = set(budget.chosen)
    pinned_indices = {i for group in pinned for i in group}

    def taker(evidence: Evidence, omitted: set[int]) -> Callable[[Candidate], Terms]:
        def take(candidate: Candidate) -> Terms:
            unit = candidate.unit
            if not copies and reserved.isdisjoint(unit.indices) and budget.add(*unit.indices):
                return frozenset(candidate.terms)
            partial = bool(copies) or not reserved.isdisjoint(unit.indices)
            options = (unit.indices, *unit.alternatives) if partial else unit.alternatives
            for piece in options:
                option = tuple(i for i in piece if i not in copies and i not in reserved)
                terms: Terms = frozenset().union(*(evidence.body[i] for i in option))
                if terms and budget.add(*option):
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
    earlier = _add_neighbors(budget, evidence, copies)
    return budget.chosen, omitted, earlier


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


def _more(
    page: tuple[Block, ...],
    ranked: list[Candidate],
    omitted: set[int],
    names: dict[int, str] | None,
) -> tuple[str, ...]:
    # Column headers and unit captions travel with the row. Only real outline
    # headings are selectors a caller can use to retrieve the omitted rows.
    outlines = {b.path: tuple(h for h in b.path if not h.table and not h.caption) for b in page}
    if names is None:
        titles = {
            heading.number: tuple(h.title for h in path[:depth])
            for path in outlines.values()
            for depth, heading in enumerate(path, 1)
        }
        names = section_names(titles.items())
    roots = {path[0].number for path in outlines.values() if path}
    enclosing = next(iter(roots)) if len(roots) == 1 else None
    selectors = dict.fromkeys(
        names[path[-1].number]
        for c in ranked
        if c.unit.indices[0] in omitted
        and (path := outlines[page[c.unit.indices[0]].path])
        and path[-1].number != enclosing
    )
    return tuple(selectors)[:4]


def _start(markdown: str, page: tuple[Block, ...], limit: int) -> tuple[str, int]:
    end = page_end(markdown, limit, 0)
    for block in page:
        if block.start >= end:
            break
        if block.kind != "prose" and end < block.start + len(block.text):
            if block.kind == "code":
                # Reserve room for the closing fence before choosing the last complete line.
                marker = fence_after_line(None, block.text.splitlines()[0])
                assert marker
                last = markdown.rfind("\n", block.start, min(end, limit - len(marker)))
                if last >= block.start and last + 1 + len(marker) <= limit:
                    return markdown[: last + 1] + marker, last + 1
            else:
                last = markdown.rfind("\n", block.start, end)
                if markdown.count("\n", block.start, last + 1) >= 2:
                    return markdown[: last + 1], last + 1
            return markdown[: block.start], block.start
    return markdown[:end], end


def _prefix_blocks(
    markdown: str, text: str, end: int, page: tuple[Block, ...], limit: int, seen: History | None
) -> tuple[Block, ...]:
    visible = blocks(text, limit)
    if seen is None:
        return visible
    # A prefix may divide a paragraph differently from a ranked excerpt of the same page.
    result = []
    i = 0
    for block in visible:
        while i + 1 < len(page) and page[i + 1].start <= block.start:
            i += 1
        cut_word = (
            block.start + len(block.text) == end
            and 0 < end < len(markdown)
            and not markdown[end - 1].isspace()
            and not markdown[end].isspace()
        )
        original = page[i]
        if block.kind == "prose" and original.text and not cut_word and original.kind == "prose":
            result.append(
                replace(
                    block,
                    source=original.source,
                    source_word=original.source_word + block.word_start - original.word_start,
                )
            )
        else:
            result.append(block)
    return tuple(result)


def _phrase_plurals(query: str, markdown: str) -> str:
    # A search for "industrial zone" missed the zoning rule written as "industrial zones".
    # Recover a missing query term without giving an already-matched noun a second vote.
    if '"' in query or "`" in query:
        return query
    pairs = re.findall(r"(?=\b([a-z]{3,})\s+([a-z]{3,})\b)", query.lower())
    if not pairs:
        return query
    page = markdown.lower()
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


def _focused_selection(focused: tuple[Block, ...], seen: History | None, total: int) -> Selection:
    visible, copies = previously_shown(focused, seen)
    fresh = tuple(block for i, block in enumerate(visible) if i not in copies)
    text, shown = assemble(fresh)
    rows = sum(b.omitted_records for b in fresh if b.kind == "table")
    items = sum(b.omitted_records for b in fresh if b.kind == "prose")
    return Selection(
        Excerpt(text, True, shown, total, (), rows, items),
        fresh,
        tuple(dict.fromkeys(copies.values())),
    )


def _unseen_selection(
    received: Excerpt, page: tuple[Block, ...], copies: dict[int, str], limit: int
) -> Selection:
    if not copies:
        return Selection(received, page)
    budget = _Budget(page, limit)
    for i in range(len(page)):
        if i not in copies:
            budget.add(i)
    visible = tuple(page[i] for i in budget.chosen)
    text, shown = assemble(visible)
    excerpt = replace(received, text=text, shown_words=shown)
    return Selection(excerpt, visible, tuple(dict.fromkeys(copies.values())))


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
    asked = asked_terms(query)
    absent = absent_terms(markdown, asked)
    if asked.whole and absent and set(absent) == set(asked.terms):
        # Nothing of a short question is on the page: say so, with a map, never the page.
        chosen = _unmatched(
            markdown,
            blocks(markdown, max_chars),
            len(markdown.split()),
            max_chars,
            seen,
            whole=False,
        )
    else:
        chosen = (
            _with_product_facts(markdown, query, max_chars, names, seen)
            or _with_place_facts(markdown, query, max_chars, names, seen)
            or _selection(markdown, query, max_chars, names=names, seen=seen, asked=asked)
        )
    if absent:
        note = absent_line(absent, asked, query, len(markdown.split()))
        chosen = replace(chosen, excerpt=replace(chosen.excerpt, absent=note))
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
    if len(markdown) <= max_chars or not (facts := product_facts(markdown)):
        return None
    block = facts_block(facts, blocks(facts.rest, max_chars))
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
    chosen = _selection(rest, query, room, names=names, seen=seen)
    excerpt = chosen.excerpt
    text = block + ("\n\n" + excerpt.text if excerpt.text else "")
    excerpt = replace(
        excerpt,
        text=text,
        shown_words=excerpt.shown_words + len(block.split()),
        total_words=len(markdown.split()),
    )
    return replace(chosen, excerpt=excerpt)


def _unmatched(
    markdown: str,
    original: tuple[Block, ...],
    total: int,
    max_chars: int,
    seen: History | None,
    *,
    whole: bool = True,
) -> Selection:
    """A short map of the page, or its start when it has fewer than two headings."""
    if whole and len(markdown) <= max_chars:
        return _unseen_selection(
            Excerpt(markdown, False, total, total, ()), original, {}, max_chars
        )
    limit = min(MAP_CHARS, max_chars)
    if outline := page_map(original, limit):
        return Selection(Excerpt(outline, False, len(outline.split()), total, (), outline=True), ())
    start, end = _start(markdown, original, limit)
    received = Excerpt(start, False, len(markdown[:end].split()), total, ())
    prefix_blocks = _prefix_blocks(markdown, start, end, original, limit, seen)
    page, copies = previously_shown(prefix_blocks, seen)
    return _unseen_selection(received, page, copies, limit)


def _literal(page: tuple[Block, ...], asked: Asked, total: int, max_chars: int) -> Selection | None:
    """Every block holding a word a short question names, then their neighbours."""
    found = literal_blocks(page, asked.terms)
    if not found:
        return None
    budget = _Budget(page, max_chars)
    for i in found:
        budget.add(i)
    for i in found:
        for j in (i - 1, i + 1):
            if 0 <= j < len(page) and page[j].path == page[i].path and j not in budget.chosen:
                budget.add(j)
    visible = tuple(page[i] for i in budget.chosen)
    text, shown = assemble(visible)
    return Selection(Excerpt(text, True, shown, total, ()), visible)


def _selection(
    markdown: str,
    query: str,
    max_chars: int,
    *,
    names: dict[int, str] | None,
    seen: History | None,
    asked: Asked | None = None,
) -> Selection:
    original = product_price_history(blocks(markdown, max_chars), query)
    total = len(markdown.split())
    expanded, required = prepare_preformatted(original, query, max_chars)
    focused, page = focus_or_rank(original, query, max_chars, ranked_page=expanded)
    if focused and (required is None or required.search(assemble(focused)[0])):
        return _focused_selection(focused, seen, total)
    # A table larger than the budget can never be shown whole. Its rows compete one by
    # one, each under the table's column headings.
    page = answering_rows(page, query, max_chars)
    page, copies = previously_shown(page, seen)
    pinned = tuple((i,) for i in product_prices(page, query)) + hours_lists(page, query, max_chars)
    query = _phrase_plurals(query, markdown)
    ranked, evidence = rank(page, query, max_chars, copies, required=required, phrases=True)
    if required is not None and not ranked:
        # Every line holding the reference was already shown in this conversation.
        required = None
        ranked, evidence = rank(page, query, max_chars, copies, phrases=True)
    matched = bool(ranked or pinned)
    asked = asked or asked_terms(query)
    # The word is there, only where ranking does not look (a caption, a heading).
    if not matched and asked.whole and (literal := _literal(original, asked, total, max_chars)):
        return literal
    if len(markdown) <= max_chars:
        return _unseen_selection(
            Excerpt(markdown, matched, total, total, ()), page, copies, max_chars
        )
    if not matched:
        return _unmatched(markdown, original, total, max_chars, seen, whole=False)
    chosen, omitted, neighbors_seen = _choose(
        page,
        ranked,
        evidence,
        max_chars,
        copies,
        _topic(page, query, max_chars, copies, required),
        pinned=pinned,
    )
    more = _more(page, ranked, omitted, names) if omitted else ()
    ranked_copies = (copies[i] for c in ranked for i in c.unit.indices if i in copies)
    reserved_copies = (copies[i] for group in pinned for i in group if i in copies)
    earlier = tuple(dict.fromkeys(chain(ranked_copies, reserved_copies, neighbors_seen)))
    visible = tuple(page[i] for i in chosen)
    text, shown = assemble(visible)
    return Selection(Excerpt(text, True, shown, total, more), visible, earlier)


def select(markdown: str, query: str, max_chars: int) -> Excerpt:
    return selection(markdown, query, max_chars).excerpt
