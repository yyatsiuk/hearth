"""Character paging shared by sequential reads and unmatched question excerpts."""

import re

from hearth.output.link_text import LinkEdit, Shortened, inside_edit, reach, shown_part


def _fence_at(text: str, offset: int) -> str | None:
    prefix = text[:offset]
    if offset < len(text) and not prefix.endswith("\n"):
        # A partial fence delimiter is not a new language or a closing fence.
        prefix = prefix[: prefix.rfind("\n") + 1]
    active: str | None = None
    for line in prefix.splitlines():
        match = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
        if match:
            marker, info = match.groups()
            if active is None:
                active = marker + info
            elif (
                marker[0] == active[0]
                and len(marker) >= len(active) - len(active.lstrip(active[0]))
                and not info.strip()
            ):
                active = None
    return active


def _cut(text: str, offset: int, end: int, minimum: int, edits: tuple[LinkEdit, ...]) -> int:
    """Move `end` back to a paragraph, line or whitespace boundary that fills `minimum`."""
    if end >= len(text):
        return end
    # Short first paragraphs (e.g. raft.pdf) must not waste most of each page's budget.
    paragraph = text.rfind("\n\n", offset, end)
    line_end = text.rfind("\n", offset, end)
    if paragraph >= offset and paragraph + 2 >= minimum:
        return paragraph + 2
    if line_end >= offset and line_end + 1 >= minimum:
        return line_end + 1
    # Minified files still need a non-empty, lossless continuation.
    whitespace = next(
        (
            i
            for i in range(end - 1, minimum - 2, -1)
            if text[i].isspace() and not inside_edit(edits, i + 1)
        ),
        None,
    )
    return whitespace + 1 if whitespace is not None else end


def page_end(text: str, max_chars: int, offset: int, edits: tuple[LinkEdit, ...] = ()) -> int:
    """Where a page of `max_chars` shown characters starting at `offset` ends.

    `edits` are links the reply writes shorter: they count as the shorter text, and a page
    never ends inside one, so the printed end is a safe offset to continue from.
    """
    if max_chars < 1 or offset < 0:
        raise ValueError("max_chars must be positive and offset must be non-negative")
    if edits:
        end = min(reach(edits, offset, max_chars, len(text)), len(text))
        minimum = reach(edits, offset, (max_chars + 1) // 2, len(text))
        if end > offset:
            return _cut(text, offset, end, minimum, edits)
    # Without edits, or when one link alone is wider than the page, count stored characters.
    end = min(offset + max_chars, len(text))
    return _cut(text, offset, end, offset + (max_chars + 1) // 2, ())


def _balanced(text: str, offset: int, body: str) -> str:
    before = _fence_at(text, offset)
    if before:
        body = before + "\n" + body
    # Balance the displayed fragment, including an opening delimiter cut mid-line.
    # Continuations still derive their language only from complete original lines.
    after = _fence_at(body, len(body))
    if after:
        marker = after[: len(after) - len(after.lstrip(after[0]))]
        body += ("" if body.endswith("\n") else "\n") + marker
    return body


def _slice(text: str, max_chars: int, offset: int) -> tuple[str, int]:
    end = page_end(text, max_chars, offset)
    return _balanced(text, offset, text[offset:end]), end


def slice_shortened(
    text: str, max_chars: int, offset: int, edits: tuple[LinkEdit, ...]
) -> tuple[str, int, Shortened]:
    """`_slice` where `max_chars` counts the shortened links; `end` is a stored offset."""
    end = page_end(text, max_chars, offset, edits)
    shown = shown_part(text, edits, offset, end)
    return _balanced(text, offset, shown.text), end, shown
