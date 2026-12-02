"""Count other matching outline sections and give a short list of retrievable selectors."""

from dataclasses import replace

from hearth.passage_blocks import Block
from hearth.passage_excerpt import Selection
from hearth.passage_ranking import _matcher
from hearth.sections import section_names


def matching_sections(
    page: tuple[Block, ...],
    omitted: set[int],
    names: dict[int, str] | None,
) -> tuple[tuple[str, ...], int]:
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
        # Numeric outline selectors leave room for the answer when breadcrumbs are long.
        names = {n: str(n) if len(name) > 28 else name for n, name in names.items()}
    roots = {path[0].number for path in outlines.values() if path}
    enclosing = next(iter(roots)) if len(roots) == 1 else None
    selectors = dict.fromkeys(
        names[path[-1].number]
        for i in sorted(omitted)
        if (path := outlines[page[i].path]) and path[-1].number != enclosing
    )
    return tuple(selectors)[:4], len(selectors)


def with_other_matches(
    chosen: Selection, page: tuple[Block, ...], query: str, names: dict[int, str] | None
) -> Selection:
    """A named or author-supplied answer skips ranking but still offers other matches."""
    shown = {h.number for b in chosen.visible for h in b.path if not h.caption and not h.table}
    match = _matcher(query, focused=True)
    omitted = set()
    for i, block in enumerate(page):
        heading = next((h for h in reversed(block.path) if not h.caption and not h.table), None)
        if (
            heading
            and heading.number not in shown
            and (match(heading.title).terms or match(block.text).terms)
        ):
            omitted.add(i)
    if not omitted:
        return chosen
    more, count = matching_sections(page, omitted, names)
    return replace(chosen, excerpt=replace(chosen.excerpt, more=more, more_sections=count))
