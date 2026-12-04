"""Additional passages for a named record and selectors for other matching sections."""

import json
from collections.abc import Callable, Iterable, Iterator
from dataclasses import replace

from hearth.answers.passages.blocks import (
    Block,
    _new_headings,
    assemble,
    prefix,
    table_rows,
    with_table_caption,
)
from hearth.answers.passages.entries import Records, record_spelling, record_subject
from hearth.answers.passages.excerpt import Selection
from hearth.answers.passages.history import History, previously_shown
from hearth.answers.passages.ranking import _evidence, _scorer, coverage, lexical_matcher
from hearth.answers.passages.repeats import repeated
from hearth.answers.passages.sentences import _breaks
from hearth.answers.passages.units import Unit
from hearth.engine.content import word_count
from hearth.output.sections import Section, section_names, sections, strip_links
from hearth.text.markdown_cells import cells

type Choice = tuple[Block, frozenset[str], float]


def _sentences(block: Block) -> Iterator[Block]:
    if block.kind != "prose" or "\n" in block.text or block.linked_text:
        return
    cuts = [(at, end) for at, end, sentence in _breaks(block.text) if sentence]
    if not cuts:
        return
    start = words = 0
    for at, end in [*cuts, (len(block.text), len(block.text))]:
        text = block.text[start:at]
        size = word_count(text)
        yield replace(
            block,
            text=text,
            start=block.start + start,
            word_start=block.word_start + words,
            words=size,
            source_word=block.source_word + words,
            joiner=" " if start else block.joiner,
        )
        start, words = end, words + size


def _weights(page: tuple[Block, ...], query: str) -> Callable[[int], float]:
    evidence = _evidence(page, lexical_matcher(query))
    score = _scorer(page, evidence)
    return lambda i: score(Unit((i,))).score if evidence.body[i] else 0.0


def _quotes(block: Block, query: str) -> Iterator[Block]:
    # A sentence can stand for its paragraph when it supplies the same missing words.
    parts = tuple(_sentences(block))
    if parts:
        for i in sorted(range(len(parts)), key=_weights(parts, query), reverse=True):
            yield parts[i]
    yield block


def _rows(page: tuple[Block, ...], records: Records, query: str) -> Iterator[Block]:
    spell = record_spelling(query)
    names = {spell(name) for name, _ in records}
    for i in range(len(page)):
        block = with_table_caption(page, i)
        if block.kind == "table" and not (block.path and block.path[-1].table):
            rows = tuple(table_rows(block))
            # A row naming a different record cannot supply this record's fields.
            named = [row for row in rows if spell(strip_links(cells(row.text)[0])) in names]
            yield from named or rows
        else:
            yield block


def _choices(
    page: tuple[Block, ...],
    records: Records,
    query: str,
    missing: frozenset[str],
    lead: Block,
    seen: History | None,
) -> Iterator[Choice]:
    about = record_subject(page, records, query)
    page, copies = previously_shown(tuple(_rows(page, records, query)), seen)
    match = lexical_matcher(query)
    # Rank the source passage for the named subject and the part of the question still open.
    uncovered = (word for word in match(query).occurrences if word in missing)
    residual = " ".join([*(name for name, _ in records), *uncovered])
    # A table row carries its caption and column labels when quoted on its own.
    displayed = tuple(replace(b, text=assemble((b,))[0]) if b.kind == "table" else b for b in page)
    score = _weights(displayed, residual)
    for i, block in enumerate(page):
        if i in copies:
            continue
        context = "\n".join(h.line for h in _new_headings(lead, block))
        authored = context + "\n" + block.text
        if not match(authored).terms & missing or not about(block, authored):
            continue
        weight = score(i)
        for quote in _quotes(block, residual):
            text = context + "\n" + quote.text
            if (added := match(text).terms & missing) and about(quote, text):
                yield quote, added, weight


def supplement(
    chosen: Selection,
    page: tuple[Block, ...],
    records: Records,
    query: str,
    limit: int,
    seen: History | None,
) -> Selection:
    missing = lexical_matcher(query)(query).terms - coverage(chosen.visible, query)
    room = limit - len(chosen.excerpt.text)
    if not missing or room <= 0:
        return chosen
    visible = chosen.visible
    choices = list(_choices(page, records, query, missing, visible[-1], seen))
    # Stop when no fitting passage supplies a question word still missing from the reply.
    while missing:
        fitting = (
            (block, terms & missing, weight, len(prefix(visible[-1], block)) + len(block.text))
            for block, terms, weight in choices
            if terms & missing
        )
        best = max(
            (c for c in fitting if c[3] <= room),
            key=lambda c: (len(c[1]), c[2]),
            default=None,
        )
        if best is None:
            break
        block, added, _, cost = best
        visible = (*visible, block)
        room -= cost
        missing -= added
        choices = [
            choice
            for choice in choices
            if choice[0].start >= block.start + len(block.text)
            or choice[0].start + len(choice[0].text) <= block.start
        ]
    if visible == chosen.visible:
        return chosen
    text, words = assemble(visible)
    return replace(
        chosen, visible=visible, excerpt=replace(chosen.excerpt, text=text, shown_words=words)
    )


def selector_names(outline: tuple[Section, ...]) -> dict[int, str]:
    """Use a global section number when a breadcrumb would crowd the follow-up line."""
    names = section_names((s.number, s.path) for s in outline)
    return {
        n: str(n) if len(json.dumps(name, ensure_ascii=False)) > 60 else name
        for n, name in names.items()
    }


def remaining_selectors(
    markdown: str, rest: str, names: dict[int, str] | None
) -> dict[int, str] | None:
    """A stripped lead can contain a heading. Keep selectors for the unmodified document."""
    start = len(markdown) - len(rest)
    if not any(line.startswith("#") for line in markdown[:start].splitlines()):
        return names
    outline = sections(markdown)
    original = selector_names(outline) if names is None else names
    remaining = (section for section in outline if section.start >= start)
    return {n: original[s.number] for n, s in enumerate(remaining, 1) if s.number in original}


def matching_sections(
    markdown: str,
    page: tuple[Block, ...],
    visible: tuple[Block, ...],
    eligible: Iterable[int],
    names: dict[int, str] | None,
    *,
    partial: bool = False,
) -> tuple[tuple[str, ...], int]:
    paths = {b.path: tuple(h.number for h in b.path if not h.caption and not h.table) for b in page}
    roots = {path[0] for path in paths.values() if path}
    # A named or fitting selection points to other sections. When the budget
    # rejects a match, a partly shown section can still supply its remaining rows.
    shown = {h.number for b in visible for h in b.path} if not partial else set()
    if len(roots) == 1:
        shown.update(roots)
    delivered = set(visible) if partial else set()
    other = dict.fromkeys(
        path[-1]
        for i in eligible
        if page[i] not in delivered and (path := paths[page[i].path]) and path[-1] not in shown
    )
    if not other:
        return (), 0
    # The full outline also includes headings omitted when source blocks were
    # prepared. Its duplicate titles determine whether a selector is unambiguous.
    selectors = selector_names(sections(markdown)) if names is None else names
    found = [selectors[n] for n in other if n in selectors]
    return tuple(found[:4]), len(found)


def other_named_matches(
    chosen: Selection,
    markdown: str,
    page: tuple[Block, ...],
    query: str,
    names: dict[int, str] | None,
    seen: History | None,
    *,
    records: bool = False,
) -> Selection:
    """Look outside a selected named entry; omit duplicated or already-read passages."""
    match = lexical_matcher(query)
    shown_titles = {
        b.path[-1].title
        for b in chosen.visible
        if b.path and not b.path[-1].caption and not b.path[-1].table
    }
    subjects = {terms for title in shown_titles if (terms := match(title).terms)}
    if not subjects:
        return chosen
    page, copies = previously_shown(page, seen)
    repeats = repeated(page)

    def matches(block: Block) -> bool:
        if not block.path:
            return False
        title = block.path[-1].title
        if records:
            # A distinct record with the same field ("phone", "December") does
            # not match the named record. The same heading under a different owner can.
            return title in shown_titles
        words = match(block.text).terms | match(title).terms
        return any(subject <= words for subject in subjects)

    eligible = (
        i for i, b in enumerate(page) if i not in copies and i not in repeats and matches(b)
    )
    more, count = matching_sections(markdown, page, chosen.visible, eligible, names)
    return replace(chosen, excerpt=replace(chosen.excerpt, more=more, more_sections=count))
