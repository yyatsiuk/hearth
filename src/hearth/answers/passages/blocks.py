"""Source positions, heading paths and indivisible Markdown blocks for passage selection."""

import hashlib
import re
import sys
from bisect import bisect_right
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from typing import Literal

from hearth.answers.passages.label_rows import continues
from hearth.answers.passages.sentences import prose_parts
from hearth.answers.passages.table_headers import (
    NUMBERED_CAPTION,
    explicit_caption,
    is_table_qualifier,
    table_caption,
    table_header_end,
)
from hearth.engine.content import word_count
from hearth.engine.pdf.table_text import ALIGNMENT_NOTE
from hearth.output.sections import encloses, fence_after_line, heading
from hearth.reply_memo import per_reply, per_reply_by_identity
from hearth.text.markdown_cells import cells

type Kind = Literal["prose", "code", "table", "row"]
# A longer paragraph is cut into pieces of at most this many characters.
_PIECE_CHARS = 1000
# The PDF reader opens each page with this line (engine/pdf/reader.py).
_PAGE_MARKER = re.compile(r"^<!-- page (\d+)(?: \(OCR\))? -->$", re.M)
# A passage that starts away from its page's marker names the page on a line of its own.
PAGE_LABEL = re.compile(r"^\[page \d+\]$", re.M)
_EDIT_LINK = re.compile(r"\[(?:编辑|編輯)\]\([^()\s]*(?:\([^()\s]*\)[^()\s]*)*\)\s*$")
_TABLE_CELL = re.compile(r":?-+:?")
_LIST_ITEM = re.compile(r"^ {0,3}(?:[-+*]|\d+[.)])[ \t]+")
# HTML lists can contain headings at several indentation levels (the Sony specs page).
_WRAPPED = re.compile(r"^[ \t]*(?:(?:[-+*]|\d+[.)])[ \t]+)+(?=#{1,6}[ \t])")
# The reader writes an image's alt text as "[Image: alt]", escaping brackets inside it.
_IMAGE_ALT = re.compile(r"\[Image: (?:\\.|[^\\\]\n])*\]")
# An oversized gallery is cut into pieces, leaving a caption's tail or head at an edge.
_CAPTION_EDGES = re.compile(
    r"^(?:\\.|[^\\\[\]\n])*\](?=\[Image: |\]\()|\[Image: (?:\\.|[^\\\]\n])*$"
)


def without_captions(text: str) -> str:
    """Text with image alt captions removed. A caption is never the text that answers."""
    # Neither pattern can match without one of these, which most linked text lacks.
    if "[Image: " not in text and "]](" not in text:
        return text
    return _IMAGE_ALT.sub(" ", _CAPTION_EDGES.sub(" ", text))


@dataclass(frozen=True, slots=True)
class Heading:
    number: int
    level: int
    title: str
    line: str
    word_start: int
    words: int
    table: bool = False
    caption: bool = False
    subject_title: str = ""  # H1 without a trailing edit link. Keep its rendered line intact.

    @property
    def list_heading(self) -> bool:
        """A heading inside a list identifies its value but is not an outline selector."""
        return self.caption and self.level <= 6


@dataclass(frozen=True, slots=True)
class Block:
    text: str
    kind: Kind
    start: int
    word_start: int
    words: int
    path: tuple[Heading, ...]
    joiner: str = "\n\n"
    source: str = ""  # Unsplit paragraph, shared by all its pieces.
    source_word: int = 0
    omitted_records: int = 0
    source_end_word: int | None = None
    # Display context for an orphaned description; the source block keeps its identity.
    definition: Heading | None = field(default=None, compare=False)
    # Authored text when a focused excerpt displays a link by its label alone.
    linked_text: str = field(default="", repr=False)
    # An original line to reopen when the displayed block was reconstructed.
    read_anchor: str = field(default="", repr=False, compare=False)
    # The PDF page the block stands on, or 0 when the source has no page markers.
    page: int = field(default=0, repr=False, compare=False)


def is_list_item(text: str) -> bool:
    return bool(text and (text[0] in " -*+" or text[0].isdecimal()) and _LIST_ITEM.match(text))


def _table_at(lines: list[str], i: int) -> bool:
    if i + 1 >= len(lines) or "|" not in lines[i] or "|" not in lines[i + 1]:
        return False
    cells = lines[i + 1].strip().strip("|").split("|")
    return all(_TABLE_CELL.fullmatch(cell.strip()) for cell in cells)


def _unaligned_end(lines: list[str], start: int) -> int | None:
    """Where the PDF records of the paragraph at `start` end, or None without the alignment note.

    PDF headers and records each end in a Markdown hard break, and the last one has none. The
    paragraph ends at a blank line, including an empty PDF row (only the hard break): a note
    beyond it is a later table's and must not attach to the preceding prose. One function
    answers both questions so a paragraph taken for records always holds the note
    `_unaligned_rows` looks for.
    """
    noted = False
    for i in range(start, len(lines)):
        line = lines[i].rstrip("\r\n")
        if not line.strip():
            return i if noted else None
        if not line.endswith("  "):
            return i + 1 if noted else None
        noted = noted or line.rstrip() == ALIGNMENT_NOTE
    return len(lines) if noted else None


def _passage_heading(line: str) -> tuple[int, str] | None:
    if line.startswith("#"):
        return heading(line.rstrip("\r\n"))
    if "#" in line and (wrapper := _WRAPPED.match(line)):
        return heading(line[wrapper.end() :].rstrip("\r\n"))
    return None


def _spans(
    lines: list[str],
) -> Iterator[tuple[int, int, Kind | Literal["unaligned"] | tuple[int, str]]]:
    i = 0
    while i < len(lines):
        start = i
        line = lines[i]
        i += 1
        if not line.strip():
            continue
        if line[0] in " \t`~" and (fence := fence_after_line(None, line)):
            while i < len(lines) and fence:
                fence = fence_after_line(fence, lines[i])
                i += 1
            yield start, i, "code"
        elif parsed := _passage_heading(line):
            yield start, i, parsed
        elif (end := _unaligned_end(lines, start)) is not None:
            i = end
            yield start, i, "unaligned"
        elif _table_at(lines, start):
            i += 1
            while i < len(lines) and "|" in lines[i] and not heading(lines[i]):
                i += 1
            yield start, i, "table"
        else:
            while (
                i < len(lines)
                and lines[i].strip()
                and not (
                    _passage_heading(lines[i])
                    or fence_after_line(None, lines[i])
                    or _LIST_ITEM.match(lines[i])
                    or _table_at(lines, i)
                )
            ):
                i += 1
            yield start, i, "prose"


def _heading_path(
    parents: tuple[Heading, ...], parsed: tuple[int, str], number: int, text: str, word_start: int
) -> tuple[Heading, ...]:
    level, title = parsed
    wrapped = not text.startswith("#")
    current = Heading(
        number,
        level,
        title,
        text if wrapped else "#" * level + " " + title,
        word_start,
        word_count(text),
        caption=wrapped,
        subject_title=title[:-2].rstrip() if level == 1 and _EDIT_LINK.search(text) else "",
    )
    if not parents or not encloses(parents[0].level, parents[0].title, level, title):
        return (current,)
    return (*(h for h in parents if encloses(h.level, h.title, level, title)), current)


def _split_prose(block: Block, limit: int, before_example: bool) -> Iterator[Block]:
    parts = prose_parts(block.text, limit, before_example)
    last_end = source_word = 0
    for at, part in parts:
        words = word_count(part)
        joiner = block.text[last_end:at] if at else "\n\n"
        yield Block(
            part,
            "prose",
            block.start + at,
            block.word_start + source_word,
            words,
            block.path,
            joiner,
            block.source,
            source_word,
        )
        last_end = at + len(part)
        source_word += words


def _unaligned_rows(
    text: str, start: int, word_start: int, path: tuple[Heading, ...]
) -> Iterator[Block]:
    """Carry the printed headings and alignment warning with every selected record."""
    lines = text.splitlines(keepends=True)
    end = next(i + 1 for i, line in enumerate(lines) if line.rstrip() == ALIGNMENT_NOTE)
    header = "".join(lines[:end])
    words = word_count(header)
    context = Heading(
        -1 - start, 7, header.rstrip(), header.rstrip(), word_start, words, caption=True
    )
    start += len(header)
    word_start += words
    key = hashlib.blake2s(header.encode("utf-8", "surrogatepass"), digest_size=16).hexdigest()
    for line in lines[end:]:
        row = line.rstrip()
        words = word_count(row)
        yield Block(
            row, "row", start, word_start, words, (*path, context), "  \n", source=key + ":" + row
        )
        start += len(line)
        word_start += words


type _Span = tuple[int, int, Kind | Literal["unaligned"] | tuple[int, str]]


def _layout(markdown: str) -> tuple[tuple[str, ...], tuple[int, ...], tuple[_Span, ...]]:
    """What a parse reads off the page whatever the room: its lines, their offsets and spans."""
    lines = markdown.splitlines(keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))
    return tuple(lines), tuple(offsets), tuple(_spans(lines))


def blocks(markdown: str, max_chars: int) -> tuple[Block, ...]:
    page, enough = _with_full_pieces(markdown)
    return page if max_chars >= enough else _with_cut_pieces(markdown, max_chars)


@per_reply
def _with_full_pieces(markdown: str) -> tuple[tuple[Block, ...], int]:
    return _parse(markdown, sys.maxsize)


@per_reply
def _with_cut_pieces(markdown: str, max_chars: int) -> tuple[Block, ...]:
    return _parse(markdown, max_chars)[0]


def _parse(markdown: str, max_chars: int) -> tuple[tuple[Block, ...], int]:
    """The blocks within `max_chars`, and the smallest room that cuts them as any larger does."""
    lines, offsets, spans = _layout(markdown)
    path: tuple[Heading, ...] = ()
    result: list[Block] = []
    word_start = number = context = 0
    limit = min(_PIECE_CHARS, max_chars)
    for i, (first, last, kind) in enumerate(spans):
        start = offsets[first]
        text = markdown[start : offsets[last]].rstrip("\r\n")
        if path and path[-1].list_heading:
            indent = len(lines[first]) - len(lines[first].lstrip(" \t"))
            while path and path[-1].list_heading:
                label = path[-1].line
                if indent > len(label) - len(label.lstrip(" \t")):
                    break
                path = path[:-1]
            under = sum(len(h.line) + 2 for h in path)
            context = max(context, under)
            limit = min(_PIECE_CHARS, max(1, max_chars - under))
        if isinstance(kind, tuple):
            # A list's ATX heading names the value beneath it but is not an outline selector.
            number += int(text.startswith("#"))
            identity = number if text.startswith("#") else -1 - start
            new_path = _heading_path(path, kind, identity, text, word_start)
            if (
                path
                and not path[-1].caption
                and path[-1] not in new_path
                and (not result or result[-1].path != path)
            ):
                result.append(Block("", "prose", start, word_start, 0, path))
            word_start += new_path[-1].words
            path = new_path
            # Subdivide oversized prose within the space left by this heading path.
            under = sum(len(h.line) + 2 for h in path)
            context = max(context, under)
            limit = min(_PIECE_CHARS, max(1, max_chars - under))
            continue
        if kind == "unaligned":
            result.extend(_unaligned_rows(text, start, word_start, path))
            word_start += word_count(text)
            continue
        before_example = False
        if kind == "prose" and i + 1 < len(spans):
            next_line, _, next_kind = spans[i + 1]
            before_example = (
                next_kind in ("code", "table") and not NUMBERED_CAPTION.match(text)
            ) or (not is_list_item(text) and is_list_item(lines[next_line]))
        source = " ".join(text.split()) if kind == "prose" else text
        block = Block(text, kind, start, word_start, word_count(text), path, source=source)
        if kind == "prose" and (
            (before_example and not explicit_caption(text)) or len(text) > limit
        ):
            result.extend(_split_prose(block, limit, before_example))
        else:
            result.append(block)
        word_start += block.words
    if path and not path[-1].caption and (not result or result[-1].path != path):
        result.append(Block("", "prose", len(markdown), word_start, 0, path))
    return _on_pages(markdown, result), _PIECE_CHARS + context


def _on_pages(markdown: str, page: list[Block]) -> tuple[Block, ...]:
    """Give each block of a PDF the page whose marker precedes it."""
    if "<!-- page " not in markdown:
        return tuple(page)
    marks = [(m.start(), int(m[1])) for m in _PAGE_MARKER.finditer(markdown)]
    starts = [start for start, _ in marks]
    return tuple(
        replace(block, page=marks[i - 1][1]) if (i := bisect_right(starts, block.start)) else block
        for block in page
    )


def with_table_caption(
    page: Sequence[Block], i: int, *, extra_qualifier: Callable[[str], bool] | None = None
) -> Block:
    block = page[i]
    if block.kind != "table":
        return block
    captions = tuple(
        part
        for part in table_caption(page, i)
        if NUMBERED_CAPTION.match(part.source or part.text)
        or is_table_qualifier(part.text)
        or (extra_qualifier and extra_qualifier(part.text))
    )
    if not captions:
        return block
    return _captioned((*captions, block))


# A table captioned or split into rows is the same objects for every room that wants them,
# so what was worked out for them is found again.
@per_reply_by_identity
def _captioned(parts: tuple[Block, ...]) -> Block:
    """The last block under the others, its captions, in its heading path."""
    *captions, block = parts
    context = tuple(
        Heading(-1 - part.start, 7, part.text, part.text, part.word_start, part.words, caption=True)
        for part in captions
    )
    return replace(block, path=(*block.path, *context))


@per_reply_by_identity
def _rows_of(table: tuple[Block]) -> tuple[Block, ...]:
    return tuple(table_rows(table[0]))


def table_passages(page: tuple[Block, ...], limit: int) -> Iterator[tuple[Block, ...]]:
    for i in range(len(page)):
        block = with_table_caption(page, i)
        if (
            block.kind == "table"
            and not (block.path and block.path[-1].table)
            and len(block.text) + len(prefix(None, block)) > limit
            and block.text.count("\n") >= 2
        ):
            yield _rows_of((block,))
        else:
            yield (block,)


def table_rows(block: Block) -> Iterator[Block]:
    """Give an oversized table a citable unit per row, carrying its column headings."""
    lines = block.text.splitlines(keepends=True)
    end = table_header_end(tuple(map(cells, lines[:10])))
    header = "".join(lines[:end])
    # Repeated values in different units or periods are separate observations.
    # Hash column context without copying it into every row's history key.
    context = "\n".join(h.line for h in block.path if h.caption)
    key = hashlib.blake2s(
        (context + "\n" + header).encode("utf-8", "surrogatepass"), digest_size=16
    ).hexdigest()
    words = word_count(header)
    heading = Heading(
        -1 - block.start, 7, lines[0].strip(), header.rstrip(), block.word_start, words, table=True
    )
    start, word_start = block.start + len(header), block.word_start + words
    for record in _records(lines[end:]):
        row = "".join(record).rstrip("\r\n")
        words = word_count(row)
        yield Block(
            row,
            "table",
            start,
            word_start,
            words,
            (*block.path, heading),
            joiner="\n",
            source=key + ":" + row,
        )
        start += sum(map(len, record))
        word_start += words


def _records(lines: Sequence[str]) -> Iterator[list[str]]:
    """A row with an empty first cell continues the labelled row above it.

    Listings drawn with spanning cells put a vehicle's name on one row and its values on
    the next rows; alone, a values row reads as another vehicle's (fueleconomy.gov, J4).
    A label row with empty values keeps the bullet rows under it (answers/passages/label_rows.py).
    """
    record: list[str] = []
    parsed: list[tuple[str, ...]] = []
    for line in lines:
        parts = cells(line)
        if record and continues(parsed, parts):
            record.append(line)
            parsed.append(parts)
            continue
        if record:
            yield record
        record, parsed = [line], [parts]
    if record:
        yield record


def _new_headings(previous: Block | None, block: Block) -> list[Heading]:
    headings = [
        h
        for h in block.path
        if previous is None
        or (h not in previous.path and not (h.caption and h.word_start == previous.word_start))
    ]
    if block.definition and (
        previous is None
        or (
            block.definition != previous.definition
            and block.definition.word_start != previous.word_start
        )
    ):
        headings.append(block.definition)
    return headings


def _prefix_context(previous: Block | None, block: Block) -> tuple[int, list[Heading]] | None:
    start = (previous.source_end_word or (previous.word_start + previous.words)) if previous else 0
    if (
        previous
        and block.path == previous.path
        and block.word_start == start
        and block.page == previous.page
    ):
        return None
    headings = _new_headings(previous, block)
    gap = block.word_start - start - sum(h.words for h in headings if h.word_start >= start)
    named = next((h for h in reversed(block.path) if not h.table and not h.caption), None)
    if block.kind == "table" and gap > 0 and not headings and named:
        # A table after skipped words names whose it is again (exploratorium.edu: two
        # "| Day | Hours |" tables in one section read as one place's hours).
        headings.append(named)
    # A discontinuous row run needs column labels below the skipped-word marker.
    if (
        block.kind == "table"
        and block.path
        and block.path[-1].table
        and block.path[-1] not in headings
    ):
        headings.append(block.path[-1])
    return gap, headings


def _needs_page(previous: Block | None, block: Block, gap: int) -> bool:
    """Whether a passage opening here names its PDF page: after a skip or on another page.

    A page's own marker already names it, and the marker has no words, so skipping it leaves
    no gap.
    """
    return bool(
        block.page
        and block.text
        and (previous is None or gap > 0 or previous.page != block.page)
        and not _PAGE_MARKER.fullmatch(block.text.strip())
    )


def prefix(previous: Block | None, block: Block) -> str:
    """The exact display cost of the gap and any new headings before this block."""
    context = _prefix_context(previous, block)
    if context is None:
        return block.joiner
    gap, headings = context
    pieces = [""] if previous else []
    if previous and gap > 0:
        pieces.append(f"[… {gap:,} words skipped …]")
    if _needs_page(previous, block, gap):
        pieces.append(f"[page {block.page}]")
    pieces.extend(h.line for h in headings)
    if block.kind == "table" and block.path and block.path[-1].table:
        return "\n\n".join(pieces) + "\n"
    if block.text:
        pieces.append("")
    return "\n\n".join(pieces)


def context_copies(quoted: str, visible: Sequence[Block]) -> Iterator[tuple[str, int]]:
    """Context headings and table headers printed more than once at the same source position."""
    seen: set[Heading] = set()
    originals: Counter[str] = Counter()
    copies: Counter[str] = Counter()
    previous = None
    for block in visible:
        if context := _prefix_context(previous, block):
            for heading in context[1]:
                (copies if heading in seen else originals)[heading.line] += 1
                seen.add(heading)
        previous = block
    # Filtering and citation assembly may have removed a copy before the reply was printed.
    padded = f"\n{quoted}\n"
    for line, count in copies.items():
        extra = padded.count(f"\n{line}\n") - originals[line]
        if extra > 0:
            yield line, min(extra, count)


def assemble(visible: Sequence[Block]) -> tuple[str, int]:
    parts: list[str] = []
    words = 0
    previous = None
    for block in visible:
        parts.extend((prefix(previous, block), block.text))
        words += block.words + sum(word_count(h.line) for h in _new_headings(previous, block))
        previous = block
    return "".join(parts), words
