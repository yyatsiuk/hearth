"""Character paging shared by sequential reads and unmatched question excerpts."""

import re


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


def page_end(text: str, max_chars: int, offset: int) -> int:
    if max_chars < 1 or offset < 0:
        raise ValueError("max_chars must be positive and offset must be non-negative")
    end = min(offset + max_chars, len(text))
    if end < len(text):
        # Short first paragraphs (e.g. raft.pdf) must not waste most of each page's budget.
        minimum = offset + (max_chars + 1) // 2
        paragraph = text.rfind("\n\n", offset, end)
        line_end = text.rfind("\n", offset, end)
        if paragraph >= offset and paragraph + 2 >= minimum:
            end = paragraph + 2
        elif line_end >= offset and line_end + 1 >= minimum:
            end = line_end + 1
        else:
            # Minified files still need a non-empty, lossless continuation (review 8).
            whitespace = next(
                (i for i in range(end - 1, minimum - 2, -1) if text[i].isspace()), None
            )
            if whitespace is not None:
                end = whitespace + 1
    return end


def _slice(text: str, max_chars: int, offset: int) -> tuple[str, int]:
    end = page_end(text, max_chars, offset)
    body = text[offset:end]
    before = _fence_at(text, offset)
    if before:
        body = before + "\n" + body
    # Balance the displayed fragment, including an opening delimiter cut mid-line.
    # Continuations still derive their language only from complete original lines.
    after = _fence_at(body, len(body))
    if after:
        marker = after[: len(after) - len(after.lstrip(after[0]))]
        body += ("" if body.endswith("\n") else "\n") + marker
    return body, end
