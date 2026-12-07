"""A focused reply when ranking found nothing to show: a map, the start, or the literal word."""

from dataclasses import replace

from hearth.answers.passages.blocks import Block, assemble, blocks
from hearth.answers.passages.budget import Budget
from hearth.answers.passages.excerpt import Excerpt, Selection
from hearth.answers.passages.history import History, previously_shown
from hearth.answers.passages.literal import Asked, literal_blocks
from hearth.answers.passages.page_map import MAP_CHARS, page_map
from hearth.engine.content import word_count
from hearth.output.paging import page_end
from hearth.output.sections import fence_after_line


def page_start(markdown: str, page: tuple[Block, ...], limit: int) -> tuple[str, int]:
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


def unseen_selection(
    received: Excerpt, page: tuple[Block, ...], copies: dict[int, str], limit: int
) -> Selection:
    if not copies:
        return Selection(received, page)
    budget = Budget(page, limit)
    for i in range(len(page)):
        if i not in copies:
            budget.add(i)
    visible = tuple(page[i] for i in budget.chosen)
    text, shown = assemble(visible)
    excerpt = replace(received, text=text, shown_words=shown)
    return Selection(excerpt, visible, tuple(dict.fromkeys(copies.values())))


def unmatched(
    markdown: str,
    original: tuple[Block, ...],
    total: int,
    max_chars: int,
    seen: History | None,
    *,
    whole: bool = True,
    preview_chars: int = MAP_CHARS,
) -> Selection:
    """A short map of the page, or its start when it has fewer than two headings."""
    if whole and len(markdown) <= max_chars:
        page, copies = previously_shown(original, seen)
        return unseen_selection(Excerpt(markdown, False, total, total, ()), page, copies, max_chars)
    limit = min(preview_chars, max_chars)
    if outline := page_map(original, limit):
        shown = word_count(outline)
        clipped = shown == total and outline.split() != markdown.split()
        return Selection(
            Excerpt(outline, False, shown, total, (), outline=True, clipped=clipped, next_offset=0),
            (),
        )
    start, end = page_start(markdown, original, limit)
    received = Excerpt(
        start,
        False,
        word_count(markdown[:end]),
        total,
        (),
        clipped=end < len(markdown.rstrip()),
        next_offset=end if end < len(markdown) else None,
    )
    prefix_blocks = _prefix_blocks(markdown, start, end, original, limit, seen)
    page, copies = previously_shown(prefix_blocks, seen)
    return unseen_selection(received, page, copies, limit)


def literal_selection(
    page: tuple[Block, ...], asked: Asked, total: int, max_chars: int
) -> Selection | None:
    """Every block holding a word a short question names, then their neighbours."""
    found = literal_blocks(page, asked.terms) if asked.whole else ()
    if not found:
        return None
    budget = Budget(page, max_chars)
    for i in found:
        budget.add(i)
    for i in found:
        for j in (i - 1, i + 1):
            if 0 <= j < len(page) and page[j].path == page[i].path and j not in budget.chosen:
                budget.add(j)
    visible = tuple(page[i] for i in budget.chosen)
    text, shown = assemble(visible)
    return Selection(Excerpt(text, True, shown, total, ()), visible)
