"""Other matching sections that can be retrieved by a single section read."""

import json
from collections.abc import Iterable
from dataclasses import replace

from hearth.answers.passages.blocks import Block
from hearth.answers.passages.excerpt import Selection
from hearth.answers.passages.history import History, previously_shown
from hearth.answers.passages.ranking import lexical_matcher
from hearth.answers.passages.repeats import repeated
from hearth.output.sections import Section, section_names, sections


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
