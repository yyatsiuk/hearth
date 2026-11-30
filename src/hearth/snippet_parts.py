"""A deep-search result's snippet: the engine's quote, then what reading the page added.

Deep search (search/deep.py) appends the page passage and the page dates to a result's
snippet on marked lines. The wire keeps them in that one field, so older clients, the
stored search cache and the eval scorer read it unchanged; a reply prints the three as
separate lines, each with its own bound (search_output.py). Until 2026-11-30 the reply
cut the whole field at 600 characters, which dropped most of the passage and every date.
"""

from dataclasses import dataclass

PASSAGE = "Page passage: "
DATES = "Page dates: "
# The passage is selected at this size: seven of eleven available gold passages fit at
# 1,200 characters, four at 650 (search/deep.py).
PASSAGE_CHARS = 1200


@dataclass(frozen=True, slots=True)
class SnippetParts:
    quote: str
    passage: str = ""
    dates: str = ""


def _cut(text: str, marker: str, *, last: bool) -> tuple[str, str] | None:
    """The text before and after the marked line, or None when there is none."""
    if text.startswith(marker):
        return "", text[len(marker) :]
    before, found, after = (text.rpartition if last else text.partition)("\n" + marker)
    return (before, after) if found else None


def split(snippet: str) -> SnippetParts:
    """The engine's quote, the page passage and the page dates of one snippet."""
    rest, dates = snippet, ""
    # The dates are appended last; a passage is page text and could hold the words.
    if (cut := _cut(rest, DATES, last=True)) is not None:
        rest, dates = cut
    if (cut := _cut(rest, PASSAGE, last=False)) is not None:
        return SnippetParts(cut[0], cut[1], dates)
    return SnippetParts(rest, "", dates)


def joined(parts: SnippetParts) -> str:
    """The wire form deep search has always written."""
    snippet = parts.quote
    if parts.passage:
        snippet = (snippet + "\n" + PASSAGE + parts.passage).lstrip()
    if parts.dates:
        snippet += "\n" + DATES + parts.dates
    return snippet
