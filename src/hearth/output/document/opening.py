"""How a page begins, beside the passages of a reply to a query.

The passages share the question's words. The fact asked for often stands in the page's first lines
in other words (a product's name and price, a scan's first page), so a reply that the caller did
not size shows a short page whole and a longer one from its start.
"""

import re
from collections.abc import Callable
from dataclasses import replace

from hearth.answers.passages.blocks import PAGE_LABEL, Block
from hearth.answers.passages.counts import visible_words
from hearth.answers.passages.excerpt import Selection
from hearth.answers.passages.page_map import without_image_lines
from hearth.models import Document
from hearth.output.link_text import Room

LABEL = "Start of the page:"
# On 53 questions both replies missed, 3,500 characters and whole pages up to 12,000 held 16 facts.
_OPENING_CHARS = 3500
WHOLE_CHARS = 12_000
WHOLE_REASON = "It is short, so it is shown whole in its own order."
_PAGES = {"html", "pdf", "text", "office"}
_TABLES = ("delimited", "table_preview", "table_lookup", "workbook")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})", re.M)
_MARKER = re.compile(r"\[… [\d,]+ words skipped …\]")
_RULE = re.compile(r"\|[\s|:-]+\|?")
_HEADING = re.compile(r"(#{1,6}) ")
_SENTENCE = re.compile(r"[.!?\u2026][\"'\u201d\u2019)\]]*(?=\s)\s*|[\u3002\uff01\uff1f]")
_SPACE = re.compile(r"\s+")
_LINK = re.compile(r"!?\[[^\[\]]*\]\([^()\s]*(?:\([^()\s]*\)[^()\s]*)*\)")
# A line this long that the opening shows is a repeat even if the page prints it again.
_SURELY_REPEATED = 40


def applies(doc: Document) -> bool:
    """A page of text: not a data file, an API record or a video transcript."""
    markdown = doc.markdown.lstrip()
    return (
        doc.content_type in _PAGES
        and not any(key in doc.meta for key in _TABLES)
        and not markdown.startswith(("## Sheet: ", "<?xml"))
        and "\n<XML>" not in markdown
    )


def shows_all(markdown: str, passages: str) -> bool:
    """Passages that miss only the page's image lines already are the whole page."""
    shown = passages.split()
    return shown == markdown.split() or shown == without_image_lines(markdown)[0].split()


def whole_page(doc: Document, chosen: Selection) -> Selection | None:
    """The whole of a short page in place of its passages; None when there is nothing to add."""
    markdown = doc.markdown
    if len(markdown) > WHOLE_CHARS or shows_all(markdown, chosen.excerpt.text):
        return None
    excerpt = replace(
        chosen.excerpt,
        text=markdown,
        shown_words=chosen.excerpt.total_words,
        more=(),
        more_sections=0,
        omitted_rows=0,
        omitted_items=0,
        outline=False,
        note="",
        update_omission="",
        clipped=False,
        budget_limited=False,
        next_offset=None,
        window=None,
    )
    return replace(chosen, excerpt=excerpt, earlier=(), outside_gaps=("", ""))


def opening_end(markdown: str) -> int:
    """Where the opening stops: the end of a line, never inside a table row or a code block.

    A line end that comes early, or none, means a long paragraph follows (a scan's page): the
    opening then ends with a sentence or a word of it.
    """
    if len(markdown) <= _OPENING_CHARS:
        return len(markdown)
    end = markdown.rfind("\n", 0, _OPENING_CHARS) + 1
    open_at: int | None = None
    mark = ""
    for fence in _FENCE.finditer(markdown, 0, end):
        if open_at is None:
            open_at, mark = fence.start(), fence[1]
        elif fence[1].startswith(mark):
            open_at = None
    if open_at is not None:
        return open_at
    if end >= _OPENING_CHARS // 2 or markdown.startswith("|", end) or _FENCE.match(markdown, end):
        return end
    return _inside_paragraph(markdown, end)


def _inside_paragraph(markdown: str, start: int) -> int:
    """The last sentence end, else word end, of the line at `start` that fits; never in a link."""
    line = markdown[start:_OPENING_CHARS]
    cuts = [m.end() for m in _SENTENCE.finditer(line)] or [m.end() for m in _SPACE.finditer(line)]
    cut = cuts[-1] if cuts else len(line)
    for link in _LINK.finditer(markdown[start : markdown.find("\n", start) + 1 or None]):
        if link.start() < cut < link.end():
            cut = link.start()
    return start + cut


def without_repeats(text: str, markdown: str, end: int) -> str:
    """The passages less the lines the opening shows, keeping what the rest still needs."""
    opening, rest = markdown[:end], markdown[end:]
    shown = {line.strip() for line in opening.splitlines()} - {""}
    later = {line.strip() for line in rest.splitlines()}

    def repeated(line: str) -> bool:
        bare = line.strip()
        if len(bare) >= _SURELY_REPEATED:
            return bare in shown or bare in opening
        return bare in shown and bare not in later

    head = opening[opening.rfind("\n") + 1 :]
    lines = _drop_code([_past_head(line, head) for line in text.split("\n")], opening)
    drop = [repeated(line) and not _structural(line) for line in lines]
    _keep_table_heads(lines, drop)
    _drop_bare_headings(lines, drop, repeated)
    return _tidy([line for line, gone in zip(lines, drop, strict=True) if not gone])


def _past_head(line: str, head: str) -> str:
    """The line less its start, when the opening ends with that start of a paragraph."""
    if len(line) < _SURELY_REPEATED:
        return line
    at = head.find(line[:_SURELY_REPEATED])
    while at >= 0:
        if line.startswith(head[at:]):
            return line[len(head) - at :].lstrip()
        at = head.find(line[:_SURELY_REPEATED], at + 1)
    return line


def _structural(line: str) -> bool:
    bare = line.strip()
    return not bare or bool(_HEADING.match(bare) or _FENCE.match(bare) or _MARKER.fullmatch(bare))


def _drop_code(lines: list[str], opening: str) -> list[str]:
    """Without the code blocks the opening shows whole; other code stays as it is, fences too."""
    kept: list[str] = []
    block: list[str] = []
    mark = ""
    for line in lines:
        fence = _FENCE.match(line)
        if not mark and not fence:
            kept.append(line)
            continue
        block.append(line)
        if not mark:
            mark = fence[1] if fence else ""
        elif fence and fence[1].startswith(mark):
            if "\n".join(block) not in opening:
                # One entry, so the line-by-line rules leave the block alone.
                kept.append("\n".join(block))
            block, mark = [], ""
    return [*kept, *(["\n".join(block)] if block else [])]


def _keep_table_heads(lines: list[str], drop: list[bool]) -> None:
    """A table with a row left keeps its header and rule."""
    at = 0
    while at < len(lines):
        stop = at
        while stop < len(lines) and lines[stop].startswith("|"):
            stop += 1
        if stop - at > 2 and _RULE.fullmatch(lines[at + 1].strip()):
            rows = not all(drop[at + 2 : stop])
            drop[at] = drop[at + 1] = not rows and drop[at]
        at = stop + 1


def _drop_bare_headings(
    lines: list[str], drop: list[bool], repeated: Callable[[str], bool]
) -> None:
    """A heading the opening shows goes when nothing under it is left."""
    for at, line in enumerate(lines):
        heading = _HEADING.match(line)
        if not heading or not repeated(line):
            continue
        for below, gone in zip(lines[at + 1 :], drop[at + 1 :], strict=True):
            inner = _HEADING.match(below)
            if inner and len(inner[1]) <= len(heading[1]):
                drop[at] = True
                break
            if not gone and below.strip() and not inner and not _MARKER.fullmatch(below.strip()):
                break
        else:
            drop[at] = True


def _tidy(lines: list[str]) -> str:
    """One blank line between paragraphs, and no page label or skip marker with nothing under it."""
    parts = [p for p in re.split(r"\n{2,}", "\n".join(lines).strip("\n")) if p.strip()]
    parts = [
        part
        for part, after in zip(parts, [*parts[1:], ""], strict=False)
        if not PAGE_LABEL.fullmatch(part) or (after and not _MARKER.fullmatch(after))
    ]
    kept: list[str] = []
    for part in parts:
        if _MARKER.fullmatch(part.strip()) and (not kept or _MARKER.fullmatch(kept[-1].strip())):
            continue
        kept.append(part)
    while kept and _MARKER.fullmatch(kept[-1].strip()):
        kept.pop()
    return "\n\n".join(kept)


def visible_past(blocks: tuple[Block, ...], end: int) -> tuple[Block, ...]:
    """The shown blocks after the opening, which a footer points at; all when none is."""
    return tuple(block for block in blocks if block.start >= end) or blocks


def after_opening(
    markdown: str,
    chosen: Selection,
    limit: int,
    room: Room,
    select: Callable[[int], Selection],
) -> tuple[Selection, str]:
    """The passages less what a long page's opening shows, and that opening.

    The room the repeats leave goes to the next passages. A short page or a reply that already
    shows the whole page stays as it is.
    """
    end = opening_end(markdown)
    if not end or len(markdown) <= WHOLE_CHARS or chosen.excerpt.text.split() == markdown.split():
        return chosen, ""
    text = without_repeats(chosen.excerpt.text, markdown, end)
    if room.size(chosen.excerpt.text) > room.size(text):
        wider = select(room.grow(limit + room.size(chosen.excerpt.text) - room.size(text)))
        more = without_repeats(wider.excerpt.text, markdown, end)
        # A larger budget can choose differently; it is taken only if it keeps every line.
        if room.size(more) <= limit and set(text.splitlines()) <= set(more.splitlines()):
            chosen, text = wider, more
    excerpt = replace(chosen.excerpt, text=text, shown_words=visible_words(text))
    return replace(chosen, excerpt=excerpt), markdown[:end].rstrip("\n")
