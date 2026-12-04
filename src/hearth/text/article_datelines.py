"""Limit date attribution to the article when a reading also includes other stories."""

import re
from collections.abc import Iterator

_RELATED = (
    r"(?:(?:related|recommended|latest|more|suggested) (?:articles|stories|posts|reading|news)"
    r"|read (?:also|next)|see also)"
)
_ABOUT = r"about this (?:page|article)"
_LINK = r"(?:[-*] )?\[[^\]\n]+\]\([^\n]+\)"
_BOUNDARY = re.compile(
    rf"^(?:(?P<marks>#{{1,6}})[ \t]+(?P<heading>[^\n]+)|(?P<link>{_LINK})"
    rf"|(?P<plain>{_RELATED}|{_ABOUT}))[ \t]*$",
    re.I | re.M,
)


def _section(boundary: re.Match[str], hidden: int, *, replies: bool = False) -> int:
    title = (boundary["heading"] or boundary["plain"] or "").strip(" *:")
    level = len(boundary["marks"] or "") or 7
    if hidden and level > hidden and not re.fullmatch(_ABOUT, title, re.I):
        return hidden
    if boundary["link"] or re.fullmatch(_LINK, title) or re.fullmatch(_RELATED, title, re.I):
        return level
    return level if replies and _REPLIES.fullmatch(title) else 0


def article_date_text(markdown: str) -> str:
    """A related section or a linked story's card can supply its own Published line.

    Leave it out through the next peer heading. An explicit 'About this page' footer
    belongs to the current article and can supply its dateline after the cards.
    """
    kept: list[str] = []
    start = hidden = 0
    for boundary in _BOUNDARY.finditer(markdown):
        level = _section(boundary, hidden)
        if level and not hidden:
            kept.append(markdown[start : boundary.start()])
        elif hidden and not level:
            start = boundary.start()
        hidden = level
    if not kept:
        return markdown
    if not hidden:
        kept.append(markdown[start:])
    return "\n".join(kept)


# Only the added Markdown route strips a list marker or emphasis around the label.
_BULLET = re.compile(r"^[-+*•][ \t]+")
_EMPHASIS = re.compile(r"^([*_]{1,3})([^*_]+?)\1")
_LINE = re.compile(r"^[^\n]*\S[^\n]*$", re.M)
_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")
_REPLIES = re.compile(
    r"(?:(?:(?:reader|user|\d+) )?comments?(?: \(\d+\))?|replies|reply (?:from|by|to) .+)", re.I
)


def _unmark(raw: str) -> tuple[str, bool]:
    line = raw.strip(" #\t\r\n")
    value = _EMPHASIS.sub(r"\2", _BULLET.sub("", line))
    return value, value != line


def date_fields(title: str, markdown: str) -> Iterator[tuple[int, str, bool]]:
    """Examples and quotations cannot date the article; other stories can only contradict it."""
    yield -1, _unmark(title)[0], True
    fence = ""
    hidden = 0
    for m in _LINE.finditer(markdown):
        raw = m[0].rstrip()
        mark = _FENCE.fullmatch(raw)
        if fence:
            if mark and mark[1].startswith(fence) and not mark[2].strip():
                fence = ""
            continue
        if mark:
            fence = mark[1]
            continue
        if raw.startswith(("    ", "\t")) or raw.lstrip().startswith(">"):
            continue
        line = raw.lstrip()
        if boundary := _BOUNDARY.fullmatch(line):
            hidden = _section(boundary, hidden, replies=True)
        elif _REPLIES.fullmatch(line):
            hidden = 7
        yield m.start(), _unmark(raw)[0].strip(" *_").replace("**", ""), not hidden


def marked_edges(
    title: str, markdown: str, opening: str, closing_chars: int, *, pdf: bool
) -> Iterator[tuple[int, str, bool]]:
    """Only complete marked lines within the original head and tail budgets can date a page."""
    head = list(_LINE.finditer(opening))
    tail = [] if pdf else list(_LINE.finditer(markdown, max(0, len(markdown) - closing_chars)))
    text, marked = _unmark(title)
    if marked:
        yield -1, text, True
    for opening_edge, lines in ((True, head if pdf else head[:15]), (False, tail[-16:])):
        for match in lines:
            text, marked = _unmark(match[0])
            if marked and (match.end() == len(markdown) or markdown[match.end()] == "\n"):
                yield match.start(), text, opening_edge
