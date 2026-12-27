"""Keenable's longer previews: cleaned as they arrive, cut to what a reply shows.

A longer preview often saves the page read. On 60 questions the first
result's preview held the answer 38 times at 250 characters, 49 at 600 and 56 at 2,000.
"""

import html
import re

from hearth.config import KEENABLE_ENGINE
from hearth.models import SearchResponse, SearchResult
from hearth.search.snippet_parts import SnippetParts, joined, split

LONG_CHARS = 2000  # each of the first results
SHORT_CHARS = 400  # each of the others
LONG_RESULTS = 3
MARK = "… (truncated)"

_TAG = re.compile(
    r"<!--.*?-->|</?(?:a|abbr|b|blockquote|br|code|dd|div|dl|dt|em|h[1-6]|hr|i|img|li|ol|p|pre"
    r"|script|small|span|strong|style|sub|sup|table|tbody|td|th|thead|tr|u|ul)\b[^<>]*>",
    re.IGNORECASE | re.DOTALL,
)
_IMAGE = re.compile(r"!\[[^\]]*\]\([^()\s]*(?:\([^()\s]*\))?[^()]*\)")
_LINK = re.compile(r"\[([^\[\]]*)\]\([^()\s]*(?:\([^()\s]*\))?[^()]*\)")
# A bold phrase, not the operator in `2**3` or a glob's `**`.
_BOLD = re.compile(r"(?<![\w*/])\*\*(?=[^\s*])([^*]+?)(?<=\S)\*\*(?![\w*/])")
_HEADING = re.compile(r"^[ \t]{0,3}#{1,6}[ \t]+", re.MULTILINE)
# Control and text-direction characters; a plain zero-width joiner stays.
_CONTROL = re.compile("[\x00-\x1f\x7f-\x9f\u200b\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff]")
_SENTENCE_END = re.compile(r"[.!?](?=\s)|[\u3002\uff01\uff1f]")


def clean(text: str) -> str:
    """Page text as one line of plain words: no markup, no control characters."""
    text = _LINK.sub(r"\1", _IMAGE.sub("", _HEADING.sub("", _TAG.sub(" ", text))))
    text = html.unescape(_BOLD.sub(r"\1", text))
    return " ".join(_CONTROL.sub(" ", text).split())


def cut(text: str, limit: int) -> str:
    """`text` within `limit`, ended at a sentence or else a word, and marked as cut."""
    if len(text) <= limit:
        return text
    head = text[: limit - len(MARK) - 1]
    ends = [match.end() for match in _SENTENCE_END.finditer(head)]
    # A sentence end far back would throw away much of what there is room for.
    if ends and ends[-1] >= len(head) * 2 // 3:
        head = head[: ends[-1]]
    elif not text[len(head)].isspace() and " " in head:
        head = head[: head.rindex(" ")]
    return f"{head.rstrip()} {MARK}"


def _shown(place: int, result: SearchResult) -> SearchResult:
    if KEENABLE_ENGINE not in result.engines:
        return result
    parts = split(result.snippet)
    quote = cut(parts.quote, LONG_CHARS if place < LONG_RESULTS else SHORT_CHARS)
    if quote == parts.quote:
        return result
    snippet = joined(SnippetParts(quote, parts.passage, parts.dates, parts.window))
    return result.model_copy(update={"snippet": snippet})


def cut_previews(response: SearchResponse) -> SearchResponse:
    """The reply as shown: a preview's length goes by the result's final place."""
    results = tuple(_shown(place, result) for place, result in enumerate(response.results))
    return response.model_copy(update={"results": results})
