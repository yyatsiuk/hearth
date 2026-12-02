"""Read on in a matched subject when the first passages leave a question open."""

import re
from collections.abc import Callable, Sequence
from dataclasses import replace

from hearth.engine.content import word_count
from hearth.passage_blocks import Block, assemble
from hearth.passage_budget import Budget
from hearth.passage_field_values import stated
from hearth.passage_page_map import MAP_CHARS
from hearth.passage_prose_sections import ordinary_paragraph
from hearth.passage_ranking import Candidate, Hit, _matcher
from hearth.passage_row_dates import cell_date
from hearth.passage_sentences import prose_breaks
from hearth.passage_worked_example import explained_example

_AUTHORSHIP = re.compile(
    r"\b(?:author(?:ed|s)?|wrote|written by|published|publication date)\b", re.I
)
_PERSON = re.compile(r"\bwho\b", re.I)


def article_byline(page: Sequence[Block], query: str) -> tuple[Block, ...]:
    """An article's title followed by its writer and date answers a question about publication."""
    if not _AUTHORSHIP.search(query):
        return ()
    first = next((b for b in page if b.text), None)
    if not first or not first.path or first.kind != "prose" or first.words > 28:
        return ()
    match = _matcher(query, focused=True)
    title = first.path[-1].title
    # "Who published the habitat survey?" can ask about a work cited by the
    # article. Every non-bibliographic subject in the query must name this title.
    subject = (
        match(query).terms
        - match(
            "write wrote written author authors authored published publication date by "
            "article paper report blog post announcement about titled"
        ).terms
    )
    if subject - match(title).terms or (
        not subject
        and not re.search(r"\b(?:this|the) (?:article|post|paper|report)\b", query, re.I)
    ):
        return ()
    lines = first.text.strip().splitlines()
    if len(lines) != 2 or not cell_date(lines[1].strip()):
        return ()
    # A navigation label beside a date (such as "last updated") is not a byline.
    words = lines[0].removeprefix("By ").split()
    return (first,) if 2 <= len(words) <= 16 and sum(w[:1].isupper() for w in words) >= 2 else ()


def _subject_lead(page: Sequence[Block], query: str) -> int | None:
    """Find the opening prose about a named subject, skipping an infobox or link strip."""
    if not _PERSON.search(query):
        return None
    match = _matcher(query, focused=True)
    for i, b in enumerate(page):
        if not ordinary_paragraph(b):
            continue
        if not b.path or len(b.path) > 1:
            return None
        return i if match(b.path[0].title).terms & match(b.text).terms else None
    return None


def _secondary_sentence(block: Block, needed: frozenset[str], match: Callable[[str], Hit]) -> Block:
    """Keep the sentence introducing the most missing terms in a secondary, distant passage."""
    if len(block.text) < 450 or not ordinary_paragraph(block):
        return block
    starts = [0, *(end for _, end, sentence in prose_breaks(block.text) if sentence)]
    ends = [*starts[1:], len(block.text)]
    spans = [(a, b) for a, b in zip(starts, ends, strict=True)]
    start, end = max(spans, key=lambda span: len(needed & match(block.text[slice(*span)]).terms))
    text = block.text[start:end].rstrip()
    if not needed & match(text).terms:
        return block
    offset = word_count(block.text[:start])
    return replace(
        block,
        text=text,
        start=block.start + start,
        words=word_count(text),
        word_start=block.word_start + offset,
        source_word=block.source_word + offset,
    )


def partial_context(
    page: tuple[Block, ...],
    ranked: Sequence[Candidate],
    selected: Sequence[int],
    limit: int,
    query: str,
    asked: frozenset[str],
    match: Callable[[str], Hit],
) -> tuple[tuple[Block, ...], bool]:
    """Read on from the strongest incomplete passage under a map-sized budget."""
    visible = tuple(page[i] for i in selected)
    if not visible:
        return visible, True
    text = assemble(visible)[0]
    # The URL, status, query, source delimiters and return instructions also occupy
    # roughly a third of the map-sized reply. Keep that space when adding context.
    room = min(limit, 2 * MAP_CHARS // 3)
    chosen = Budget(page, room)
    lead = _subject_lead(page, query)
    anchor = next((i for c in ranked for i in c.unit.indices if i in selected), selected[0])
    if (
        lead is not None
        and ranked
        and not (set(ranked[0].terms) - match(page[lead].path[0].title).terms)
        and chosen.add(lead)
    ):
        # No ranked passage supplies any fact beyond the subject's name. Introduce
        # the subject in the author's own words before directing the reader onward.
        return (page[lead],), True
    if lead is not None and lead not in selected and page[lead].path == page[anchor].path:
        # The introduction identifies the people referred to later by surname.
        with_lead = Budget(page, min(limit, MAP_CHARS))
        if with_lead.add(*sorted((lead, anchor))):
            chosen = with_lead
    elif len(text) > room:
        needed = asked - match(page[anchor].text).terms
        result = tuple(
            _secondary_sentence(page[i], needed, match)
            if page[i].path != page[anchor].path
            else page[i]
            for i in selected
        )
        return result, True
    for i in selected:
        chosen.add(i)
    if not chosen.chosen:
        return visible, True
    # Once the subject is located, its own continuous explanation can give the
    # missing fact several paragraphs later, without ever naming that fact.
    owner = page[anchor].path
    for neighbor in range(anchor + 1, len(page)):
        block = page[neighbor]
        if block.path != owner or not ordinary_paragraph(block) or not chosen.add(neighbor):
            break
        if asked <= match(assemble(tuple(page[i] for i in chosen.chosen))[0]).terms:
            break
    previous = anchor - 1
    if (
        previous >= 0
        and page[previous].path == owner
        and ordinary_paragraph(page[previous])
        and match(page[previous].text).terms
    ):
        chosen.add(previous)
    result = tuple(page[i] for i in chosen.chosen)
    text = assemble(result)[0]
    return result, not asked <= match(text).terms | stated(text)


def other_clause(
    page: tuple[Block, ...], chosen: tuple[Block, ...], query: str, limit: int
) -> tuple[Block, ...]:
    """When a named section answers one question, look for the other one independently."""
    clauses = re.split(r",?\s+and\s+(?=(?:who|which|when|where|what|how|why)\b)", query, flags=re.I)
    if len(clauses) != 2:
        return chosen
    text = assemble(chosen)[0]
    shown = set(chosen)
    for clause in clauses:
        match = _matcher(clause, focused=True)
        missing = match(clause).terms - match(text).terms
        if not missing:
            continue
        choices = [
            (match(b.text).terms & missing, b)
            for b in page
            if b not in shown and ordinary_paragraph(b)
        ]
        if not choices:
            continue
        hits, block = max(choices, key=lambda row: (len(row[0]), match(row[1].text).quality))
        if hits and len(match(block.text).terms) > len(match(text).terms):
            shown.add(block)
    result = tuple(sorted(shown, key=lambda b: b.start))
    return result if len(assemble(result)[0]) <= min(2500, limit) else chosen


def _person_subject(
    page: Sequence[Block], query: str, title: str, text: str, limit: int
) -> tuple[Block, ...]:
    """An action mentioned elsewhere on the page may have a different object."""
    question = re.fullmatch(r"who\s+(\w+)\s+(?:the\s+)?(.+?)[?]?", query.strip(), re.I)
    if not question or not title or not _PERSON.match(query):
        return ()
    action, subject = question.groups()
    words = _matcher(subject, focused=True)
    if not words(subject).terms or not words(subject).terms <= words(title).terms:
        return ()
    verb = _matcher(action, focused=True)
    # A nearby subject connects the actor's verb to the requested object in either
    # active or passive prose. New sentences do not inherit the previous verb.
    subject_words = words(subject).terms
    for sentence in re.split(r"[.!?\n]", text):
        tokens = sentence.split()
        for i, token in enumerate(tokens):
            if verb(token).terms:
                adjacent = " ".join(tokens[max(0, i - 4) : i + 5])
                if subject_words <= words(adjacent).terms:
                    return ()
    lead = _subject_lead(page, query)
    if lead is None or len(assemble((page[lead],))[0]) > min(limit, MAP_CHARS):
        return ()
    return (page[lead],)


def complete_partial(
    page: tuple[Block, ...],
    ranked: Sequence[Candidate],
    visible: tuple[Block, ...],
    query: str,
    limit: int,
    title: str,
) -> tuple[tuple[Block, ...], bool]:
    match = _matcher(query, focused=True)
    named = " ".join(re.findall(r"(?<!\w)(?:[A-Z][A-Z0-9_]+|[a-z]+[A-Z]\w*)\b", query))
    asked = match(query).terms - (match(title).terms & match(named).terms)
    text = assemble(visible)[0]
    if lead := _person_subject(page, query, title, text, limit):
        return lead, True
    if asked <= match(text).terms | stated(text):
        return visible, False
    if example := explained_example(page, ranked, query, min(MAP_CHARS, limit)):
        return example, not asked <= match(assemble(example)[0]).terms
    indices = {id(b): i for i, b in enumerate(page)}
    # A list or table clipped to the caller's remaining budget is a fresh block.
    # Keep those exact shown rows, which may be the only part of the unit that fits.
    if any(id(b) not in indices for b in visible):
        return visible, True
    return partial_context(
        page, ranked, [indices[id(b)] for b in visible], limit, query, asked, match
    )
