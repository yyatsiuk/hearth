"""Source positions, heading paths and indivisible Markdown blocks for passage selection."""

import hashlib
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Literal

from hearth.sections import fence_after_line, heading

type Kind = Literal["prose", "code", "table"]
_TABLE_CELL = re.compile(r":?-+:?")
_SPACE = re.compile(r"\s")
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=\S)")
_LIST_ITEM = re.compile(r"^ {0,3}(?:[-+*]|\d+[.)])[ \t]+")


@dataclass(frozen=True, slots=True)
class Heading:
    number: int
    level: int
    title: str
    line: str
    word_start: int
    words: int
    table: bool = False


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


def is_list_item(text: str) -> bool:
    return bool(text and (text[0] in " -*+" or text[0].isdecimal()) and _LIST_ITEM.match(text))


def prose_parts(text: str, limit: int) -> Iterator[tuple[int, str]]:
    """Subdivide oversized prose at sentence, then word boundaries."""
    start = 0
    while len(text) - start > limit:
        end = start + limit
        boundaries = list(_SENTENCE.finditer(text, start, end + 1))
        boundary = boundaries[-1] if boundaries else None
        if boundary is not None:
            end = boundary.start()
        else:
            last_space = max(text.rfind(" ", start, end + 1), text.rfind("\n", start, end + 1))
            if last_space > start:
                end = last_space
            else:
                # A long URL or identifier is indivisible; never invent a partial token.
                space = _SPACE.search(text, end)
                end = space.start() if space else len(text)
        if chunk := text[start:end].rstrip():
            yield start, chunk
        start = end
        while start < len(text) and text[start].isspace():
            start += 1
    if start < len(text):
        yield start, text[start:]


def _parts(text: str, limit: int, before_example: bool) -> Iterator[tuple[int, str]]:
    # An example needs its introduction even when the preceding paragraph is too long.
    if before_example and (ends := list(_SENTENCE.finditer(text))):
        last = ends[-1]
        yield from prose_parts(text[: last.start()], limit)
        yield last.end(), text[last.end() :]
    else:
        yield from prose_parts(text, limit)


def _table_at(lines: list[str], i: int) -> bool:
    if i + 1 >= len(lines) or "|" not in lines[i] or "|" not in lines[i + 1]:
        return False
    cells = lines[i + 1].strip().strip("|").split("|")
    return all(_TABLE_CELL.fullmatch(cell.strip()) for cell in cells)


def _spans(lines: list[str]) -> Iterator[tuple[int, int, Kind | tuple[int, str]]]:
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
        elif line.startswith("#") and (parsed := heading(line.rstrip("\r\n"))):
            yield start, i, parsed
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
                    heading(lines[i].rstrip("\r\n"))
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
    current = Heading(
        number, level, title, "#" * level + " " + title, word_start, len(text.split())
    )
    if not parents or level <= parents[0].level:
        return (current,)
    return (*(h for h in parents if h.level < level), current)


def _split_prose(block: Block, limit: int, before_example: bool) -> Iterator[Block]:
    parts = _parts(block.text, limit, before_example)
    last_end = source_word = 0
    for at, part in parts:
        words = len(part.split())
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


def blocks(markdown: str, max_chars: int) -> tuple[Block, ...]:
    lines = markdown.splitlines(keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))
    path: tuple[Heading, ...] = ()
    result: list[Block] = []
    word_start = number = 0
    limit = min(1000, max_chars)
    spans = list(_spans(lines))
    for i, (first, last, kind) in enumerate(spans):
        start = offsets[first]
        text = markdown[start : offsets[last]].rstrip("\r\n")
        if isinstance(kind, tuple):
            number += 1
            new_path = _heading_path(path, kind, number, text, word_start)
            if (
                path
                and new_path[-1].level <= path[-1].level
                and (not result or result[-1].path != path)
            ):
                result.append(Block("", "prose", start, word_start, 0, path))
            word_start += new_path[-1].words
            path = new_path
            # Subdivide oversized prose within the space left by this heading path.
            limit = min(1000, max(1, max_chars - sum(len(h.line) + 2 for h in path)))
            continue
        before_example = False
        if kind == "prose" and i + 1 < len(spans):
            next_line, _, next_kind = spans[i + 1]
            before_example = next_kind in ("code", "table") or (
                not is_list_item(text) and is_list_item(lines[next_line])
            )
        words = text.split()
        source = " ".join(words) if kind == "prose" else text
        block = Block(text, kind, start, word_start, len(words), path, source=source)
        if kind == "prose" and (before_example or len(text) > limit):
            result.extend(_split_prose(block, limit, before_example))
        else:
            result.append(block)
        word_start += block.words
    if path and (not result or result[-1].path != path):
        result.append(Block("", "prose", len(markdown), word_start, 0, path))
    return tuple(result)


def split_oversized_tables(page: tuple[Block, ...], limit: int) -> Iterator[Block]:
    for block in page:
        if (
            block.kind == "table"
            and len(block.text) + len(prefix(None, block)) > limit
            and block.text.count("\n") >= 2
        ):
            yield from table_rows(block)
        else:
            yield block


def table_rows(block: Block) -> Iterator[Block]:
    """Give an oversized table a citable unit per row, carrying its column headings."""
    lines = block.text.splitlines(keepends=True)
    header = "".join(lines[:2])
    # Shared column identity without copying a potentially long header into every row key.
    key = hashlib.blake2s(header.encode("utf-8", "surrogatepass"), digest_size=16).hexdigest()
    words = len(header.split())
    heading = Heading(
        -1 - block.start, 7, lines[0].strip(), header.rstrip(), block.word_start, words, table=True
    )
    start, word_start = block.start + len(header), block.word_start + words
    for line in lines[2:]:
        row = line.rstrip("\r\n")
        words = len(row.split())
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
        start += len(line)
        word_start += words


def prefix(previous: Block | None, block: Block) -> str:
    """The exact display cost of the gap and any new headings before this block."""
    start = previous.word_start + previous.words if previous else 0
    if previous and block.path == previous.path and block.word_start == start:
        return block.joiner
    headings = [h for h in block.path if previous is None or h not in previous.path]
    gap = block.word_start - start - sum(h.words for h in headings if h.word_start >= start)
    pieces = [""] if previous else []
    if previous and gap:
        pieces.append(f"[… {gap:,} words skipped …]")
    pieces.extend(h.line for h in headings)
    if block.kind == "table" and block.path and block.path[-1].table:
        # A discontinuous row run needs column labels below the skipped-word marker.
        if block.path[-1] not in headings:
            pieces.append(block.path[-1].line)
        return "\n\n".join(pieces) + "\n"
    if block.text:
        pieces.append("")
    return "\n\n".join(pieces)


def assemble(visible: Sequence[Block]) -> tuple[str, int]:
    parts: list[str] = []
    words = 0
    previous = None
    for block in visible:
        parts.extend((prefix(previous, block), block.text))
        words += block.words + sum(
            len(h.line.split()) for h in block.path if not previous or h not in previous.path
        )
        previous = block
    return "".join(parts), words
