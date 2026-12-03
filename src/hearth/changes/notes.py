"""Release notes as Markdown blocks with full parent heading ancestry.

A block is what trimming keeps or drops whole: a list item with its continuation lines,
a paragraph, or a fenced code block (never cut, so no fence is left open). Each block
records the chain of headings it sits under so that whenever a subset of blocks is shown,
every shown line still stands under its original parent headings (D4).

Priority inside an entry:
1. `section_key`: blocks under a heading announcing breaking changes, migration/upgrade,
   removals/dropped support, deprecations or end-of-life (`HEADING_KEY_WORDS`);
2. `key` (without `section_key`): blocks whose own text announces a breaking change,
   removal or deprecation (`KEY_WORDS`);
3. ordinary blocks, in document order.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from hearth.answers.passages.table_headers import cells

# Headings whose entire section is kept first when an entry is cut (D4).
HEADING_KEY_WORDS = re.compile(
    r"\bbreaking\b|\bbreaks\b|incompatib"
    r"|\bmigrat(?:ion|ing|e)\b|\bupgrad(?:e(?!\s+dependenc)|ing)\b"
    r"|\bremoved\b|\bremovals?\b|\bdropped\b"
    r"|\b(?:drop|remove)(?:s|d|ped|ping)?\b[^\n]{0,40}\bsupport"
    r"|\bdeprecat|\bend[- ]of[- ]life\b",
    re.I,
)
# Words that announce what a caller of the library must change. The imperative "remove"
# is left out: in vite's and fastapi's notes it named internal clean-ups ("Remove obsolete
# docs snippet commands"); "removed", "removal(s)" and "remove support" announce removals.
KEY_WORDS = re.compile(
    r"\bbreaking\b|\bbreaks\b|incompatib|\bdeprecat|\bremoved\b|\bremovals?\b"
    r"|\b(?:drop|remove)(?:s|d|ped|ping)?\b[^\n]{0,40}\bsupport|\bno longer\b"
    r"|\bend[- ]of[- ]life\b",
    re.I,
)
_FENCE = re.compile(r"\s{0,3}(`{3,}|~{3,})")
_HEADING = re.compile(r"\s{0,3}(#{1,6})\s+\S")
# A line that is only bold text works as a heading in many changelogs: "**Breaking:**".
_BOLD_HEADING = re.compile(r"\s{0,3}(?:\*\*|__)[^*_\n]+(?:\*\*|__):?\s*")
_ITEM = re.compile(r"\s{0,3}(?:[-*+]|\d{1,3}[.)])\s+\S")
_DOWNLOAD_HEADING = re.compile(r"\s*#{1,6}\s+downloads?(?:\s+for\s+\S+)?\s*", re.I)
_CHECKSUM = re.compile(r"sha-?(?:256|512)(?: hash)?|checksum", re.I)
BOLD_LEVEL = 7
REPEATED = "[repeated above]"


@dataclass(frozen=True, slots=True)
class Heading:
    id: int
    level: int
    text: str


@dataclass(frozen=True, slots=True)
class Block:
    text: str
    key: bool
    headings: tuple[Heading, ...] = ()
    section_key: bool = False
    # Fence repair and the heading-only fallback may change what is displayed.
    original: str | None = None
    continues_item: bool = False

    @property
    def identity(self) -> str:
        return self.text if self.original is None else self.original


@dataclass(frozen=True, slots=True)
class Appearance:
    """Earliest kept copy in output order and whether another kept release shares it."""

    first: tuple[int, int]
    shared: bool = False


def including(previous: Appearance | None, release: int, block: int) -> Appearance:
    position = (release, block)
    if previous is None:
        return Appearance(position)
    return Appearance(
        min(previous.first, position), previous.shared or previous.first[0] != release
    )


def repeat_markers(
    seen: Mapping[str, Appearance], release: int, item_blocks: Sequence[Block], kept: Sequence[int]
) -> dict[int, str]:
    """One marker for adjacent repeated paragraphs of the same list item (Kubernetes backports)."""
    markers: dict[int, str] = {}
    start = lines = 0
    for i in kept:
        block = item_blocks[i]
        appearance = seen[block.identity]
        if not appearance.shared or appearance.first == (release, i):
            continue
        if not block.continues_item or i - 1 not in markers:
            start, lines = i, 0
        lines += block.identity.count("\n") + 1
        if i == start:
            markers[i] = REPEATED
        else:
            markers[start] = f"[repeated above: {lines} lines]"
            markers[i] = ""
    return markers


def blocks(notes: str) -> tuple[Block, ...]:
    result: list[Block] = []
    # Stack of (Heading, matches_priority_heading) from outermost to innermost.
    stack: list[tuple[Heading, bool]] = []
    heading_id = 0
    list_indent: int | None = None
    for text, level, original in _split(notes):
        if level is not None:
            list_indent = None
            while stack and stack[-1][0].level >= level:
                stack.pop()
            stack.append((Heading(heading_id, level, text), bool(HEADING_KEY_WORDS.search(text))))
            heading_id += 1
            continue
        ancestors = tuple(h for h, _ in stack)
        in_key_section = any(flag for _, flag in stack)
        indent = len(text) - len(text.lstrip(" \t"))
        continues_item = list_indent is not None and indent >= list_indent
        if item := _ITEM.match(text):
            list_indent, continues_item = item.end() - 1, False
            # Kubernetes wraps " - text" at column two, one space before its content column.
            if text.startswith(" - ") and re.search(r"\n  \S", text):
                list_indent = 2
        elif not continues_item:
            list_indent = None
        result.append(
            Block(
                text=text,
                key=in_key_section or bool(KEY_WORDS.search(text)),
                headings=ancestors,
                section_key=in_key_section,
                original=original,
                continues_item=continues_item,
            )
        )
    if not result and stack:
        joined = "\n".join(h.text for h, _ in stack)
        in_key = any(flag for _, flag in stack)
        result.append(Block(text=joined, key=in_key, section_key=in_key, original=notes))
    return tuple(result)


def render_blocks(
    item_blocks: Sequence[Block], kept: Sequence[int], *, markers: Mapping[int, str] | None = None
) -> list[str]:
    """Kept blocks in order, emitting every ancestor heading not already open."""
    lines: list[str] = []
    open_path: tuple[Heading, ...] = ()
    for index in kept:
        block = item_blocks[index]
        text = markers.get(index, block.text) if markers else block.text
        if not text:
            continue
        common = 0
        for prev, curr in zip(open_path, block.headings, strict=False):
            if prev.id != curr.id:
                break
            common += 1
        if block.headings and common == len(block.headings) < len(open_path):
            # A deferred table can return from a child section to its parent. Reopen the parent.
            common -= 1
        for heading in block.headings[common:]:
            lines.append(heading.text)
        open_path = block.headings
        lines.append(text)
    return lines


def _inventory_columns(text: str) -> tuple[str, ...]:
    header, _, rows = text.partition("\n")
    if "|" not in header:
        return ()
    rule, _, data = rows.partition("\n")
    separators = cells(rule)
    if len(separators) != 2 or not all(re.fullmatch(r":?-{3,}:?", c) for c in separators):
        return ()
    return cells(header.casefold()) if "|" in data.partition("\n")[0] else ()


def split_downloads(parsed: tuple[Block, ...]) -> tuple[tuple[Block, ...], tuple[Block, ...]]:
    """Show confirmed Downloads sections last. Only artifact tables lose allocation priority."""
    sections: set[int] = set()
    tables: set[int] = set()
    for i, block in enumerate(parsed):
        heading = next((h for h in block.headings if _DOWNLOAD_HEADING.fullmatch(h.text)), None)
        if heading is None:
            continue
        columns = _inventory_columns(block.text)
        if (
            len(columns) == 2
            and columns[0] in {"file", "filename"}
            and _CHECKSUM.fullmatch(columns[1])
        ):
            sections.add(heading.id)
            tables.add(i)
        elif columns == ("name", "architectures"):
            tables.add(i)
    if not sections:
        return parsed, ()
    changes: list[Block] = []
    download_notes: list[Block] = []
    tables_last: list[Block] = []
    for i, block in enumerate(parsed):
        if not any(h.id in sections for h in block.headings):
            changes.append(block)
        elif i in tables:
            tables_last.append(block)
        else:
            download_notes.append(block)
    return (*changes, *download_notes), tuple(tables_last)


def rendered_chars(
    item_blocks: Sequence[Block], kept: Sequence[int], *, markers: Mapping[int, str] | None = None
) -> int:
    """Exact character count of `\"\\n\".join(render_blocks(item_blocks, kept))`."""
    if not kept:
        return 0
    lines = render_blocks(item_blocks, kept, markers=markers)
    return sum(map(len, lines)) + len(lines) - 1


def _split(text: str) -> list[tuple[str, int | None, str | None]]:
    """Display text, heading level and original text if repaired, in source order."""
    lines = text.split("\n")
    found: list[tuple[str, int | None, str | None]] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            i += 1
        elif fence := _FENCE.match(line):
            end = _fence_end(lines, i, fence[1])
            body = "\n".join(lines[i : end + 1])
            if end >= len(lines):
                found.append((f"{body}\n{fence[1]}", None, body))
            else:
                found.append((body, None, None))
            i = end + 1
        elif heading := _HEADING.match(line):
            found.append((line, len(heading[1]), None))
            i += 1
        elif _BOLD_HEADING.fullmatch(line):
            found.append((line, BOLD_LEVEL, None))
            i += 1
        else:
            end = _paragraph_end(lines, i)
            found.append(("\n".join(lines[i:end]), None, None))
            i = end
    return found


def _fence_end(lines: list[str], start: int, marker: str) -> int:
    for j in range(start + 1, len(lines)):
        if lines[j].strip().startswith(marker[0] * len(marker)):
            return j
    return len(lines)


def _paragraph_end(lines: list[str], start: int) -> int:
    """A list item runs until the next item; a paragraph until a blank line or a heading."""
    j = start + 1
    while j < len(lines):
        line = lines[j]
        if (
            not line.strip()
            or _HEADING.match(line)
            or _FENCE.match(line)
            or _ITEM.match(line)
            or _BOLD_HEADING.fullmatch(line)
        ):
            break
        j += 1
    return j
