"""Release notes as Markdown blocks, with the blocks that announce breaking changes marked.

A block is what trimming keeps or drops whole: a list item with its continuation lines,
a paragraph, or a fenced code block (never cut, so no fence is left open), each with the
headings right above it. A block is a key block when it mentions a breaking change, a removal or a
deprecation, or sits under a heading that does ("### Breaking changes" followed by
bullets that never say "breaking"). Key blocks are kept before ordinary ones.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Words that announce what a caller of the library must change. The imperative "remove"
# is left out: in vite's and fastapi's notes it named internal clean-ups ("Remove obsolete
# docs snippet commands"); "removed", "removal" and "remove support" announce removals.
KEY_WORDS = re.compile(
    r"\bbreaking\b|\bbreaks\b|incompatib|\bdeprecat|\bremoved\b|\bremoval\b"
    r"|\b(?:drop|remove)(?:s|d|ped|ping)?\b[^\n]{0,40}\bsupport|\bno longer\b"
    r"|\bend[- ]of[- ]life\b",
    re.I,
)
_FENCE = re.compile(r"\s{0,3}(`{3,}|~{3,})")
_HEADING = re.compile(r"\s{0,3}(#{1,6})\s+\S")
# A line that is only bold text works as a heading in many changelogs: "**Breaking:**".
_BOLD_HEADING = re.compile(r"\s{0,3}(?:\*\*|__)[^*_\n]+(?:\*\*|__):?\s*")
_ITEM = re.compile(r"\s{0,3}(?:[-*+]|\d{1,3}[.)])\s+\S")
BOLD_LEVEL = 7


@dataclass(frozen=True, slots=True)
class Block:
    text: str
    key: bool


def blocks(notes: str) -> tuple[Block, ...]:
    result = []
    key_level: int | None = None
    # Headings travel with the block after them, so no heading is kept without content.
    pending: list[str] = []
    for text, level in _split(notes):
        if level is not None:
            # A heading at the same or a higher level ends the key section above it.
            if key_level is not None and level <= key_level:
                key_level = None
            if key_level is None and KEY_WORDS.search(text):
                key_level = level
            pending.append(text)
            continue
        joined = "\n".join([*pending, text])
        pending = []
        result.append(Block(joined, key_level is not None or bool(KEY_WORDS.search(joined))))
    if pending:
        joined = "\n".join(pending)
        result.append(Block(joined, bool(KEY_WORDS.search(joined))))
    return tuple(result)


def _split(text: str) -> list[tuple[str, int | None]]:
    """(block text, heading level or None) in order; blank lines only separate blocks."""
    lines = text.split("\n")
    found: list[tuple[str, int | None]] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            i += 1
        elif fence := _FENCE.match(line):
            end = _fence_end(lines, i, fence[1])
            body = lines[i : end + 1]
            if end >= len(lines):
                body.append(fence[1])  # an unclosed fence is closed, not left open
            found.append(("\n".join(body), None))
            i = end + 1
        elif heading := _HEADING.match(line):
            found.append((line, len(heading[1])))
            i += 1
        elif _BOLD_HEADING.fullmatch(line):
            found.append((line, BOLD_LEVEL))
            i += 1
        else:
            end = _paragraph_end(lines, i)
            found.append(("\n".join(lines[i:end]), None))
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
