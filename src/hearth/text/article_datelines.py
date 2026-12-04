"""Markdown lines that can carry the current article's own dateline."""

import re
from collections.abc import Iterator, Sequence

_RELATED = (
    r"(?:(?:related|recommended|latest|more|suggested) (?:articles|stories|posts|reading|news)"
    r"|read (?:also|next)|see also|(?:(?:reader|user|\d+) )?comments?(?: \(\d+\))?"
    r"|replies|reply (?:from|by|to) .+)"
)
_ABOUT = r"about this (?:page|article)"
_LINK = r"(?:[-*] )?\[[^\]\n]+\]\([^\n]+\)"
_BOUNDARY = re.compile(
    rf"(?:(?P<marks>#{{1,6}})[ \t]+(?P<heading>.+)|(?P<link>{_LINK})"
    rf"|(?P<plain>{_RELATED}|{_ABOUT}))",
    re.I,
)
# A byline or a download control stays with the article; neither starts a related story.
_BYLINE_OR_CONTROL = re.compile(r"^\[Download\b|\]\([^)]*/(?:authors?|profiles?)/", re.I)
_TOP = re.compile(r"\[(?:back to )?top\]\(.+\)", re.I)
_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")


def _prose_lines(lines: Sequence[str]) -> Iterator[tuple[int, str]]:
    """Fences, indented code and block quotes contain examples or someone else's words."""
    fence = ""
    for index, raw in enumerate(lines):
        marker = _FENCE.fullmatch(raw.rstrip())
        if fence:
            if marker and marker[1].startswith(fence) and not marker[2].strip():
                fence = ""
        elif marker:
            fence = marker[1]
        elif not raw.startswith(("    ", "\t")) and not raw.lstrip().startswith(">"):
            yield index, raw


def article_lines(lines: Sequence[str]) -> Iterator[tuple[int, str, bool]]:
    """Report whether prose belongs to the article; a linked card may still veto a date."""
    hidden = 0
    card = False
    for index, raw in _prose_lines(lines):
        line = raw.rstrip()
        if boundary := _BOUNDARY.fullmatch(line):
            title = (boundary["heading"] or boundary["plain"] or "").strip(" *:")
            level = len(boundary["marks"] or "") or 7
            footer = re.fullmatch(_ABOUT, title, re.I)
            if boundary["link"] and _TOP.fullmatch(line):
                if card:
                    hidden, card = 0, False
                continue
            if boundary["link"] and _BYLINE_OR_CONTROL.search(line):
                continue
            if hidden and level > hidden and not footer:
                continue
            if re.fullmatch(_RELATED, title, re.I):
                hidden, card = level, False
            elif boundary["link"] or re.fullmatch(_LINK, title):
                if not hidden or card:
                    hidden, card = level, True
            else:
                hidden, card = 0, False
        if not hidden or card:
            # A linked edition may contradict a page field, but cannot establish one.
            yield index, raw, not hidden


def article_date_text(markdown: str) -> str:
    """A sidebar or linked story may have a different publication or revision date."""
    return "".join(raw for _, raw, own in article_lines(markdown.splitlines(keepends=True)) if own)
