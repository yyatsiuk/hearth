"""Carry a table's marked footnotes when quoting its rows, with their source positions."""

import re
from collections.abc import Sequence

from hearth.answers.passages.blocks import Block, assemble

# Conventional footnote signs, per the Chicago Manual of Style, "Symbols for note references".
# A Markdown escape or an HTML superscript can survive in the printed note (CDC, S13b).
_MARK = re.compile(r"^\s*(?:<sup>)?\\?(\*|[†‡§¶]|\[\^?\d+\])(?:</sup>)?:?\s+", re.M)
_STAR = re.compile(r"\\\*|(?<=\w)\*(?!\*)")


def table_note_indices(page: Sequence[Block], i: int) -> tuple[int, ...]:
    """Adjacent notes whose reference occurs in the table, including split paragraphs."""
    table = page[i]
    if table.kind != "table":
        return ()
    path = tuple(h for h in table.path if not h.table and not (h.caption and not h.list_heading))
    j = i + 1
    notes: list[int] = []
    while j < len(page) and page[j].kind == "prose" and page[j].path == path:
        end = j + 1
        while end < len(page) and page[end].source_word and page[end].source == page[j].source:
            end += 1
        paragraph = page[j].text + "".join(b.joiner + b.text for b in page[j + 1 : end])
        marks = {m[1] for m in _MARK.finditer(paragraph)}
        if not any(_STAR.search(table.text) if m == "*" else m in table.text for m in marks):
            break
        notes.extend(range(j, end))
        j = end
    return tuple(notes)


def with_table_notes(
    page: Sequence[Block], selected: tuple[Block, ...], limit: int
) -> tuple[Block, ...]:
    """Add the marked notes after a compact table whose displayed rows fit the budget."""
    # Projected rows carry their original table's end position, including omitted rows.
    ends = {b.source_end_word or b.word_start + b.words for b in selected if b.kind == "table"}
    if not ends:
        return selected
    for i, b in enumerate(page):
        if b.kind != "table" or b.word_start + b.words not in ends:
            continue
        if notes := table_note_indices(page, i):
            extra = [page[j] for j in notes if page[j] not in selected]
            trial = tuple(sorted((*selected, *extra), key=lambda b: b.start))
            if len(assemble(trial)[0]) <= limit:
                selected = trial
    return selected
