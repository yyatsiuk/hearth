"""A deep-search result's snippet: the engine's quote, then what reading the page added.

Deep search (search/deep.py) appends the page passage and the page dates to a result's
snippet on marked lines. The wire format, cache and eval scorer use that one field.
The reply gives the quote, passage and dates separate lines and size limits so a long
quote cannot displace the other two (search_output.py).
"""

from dataclasses import dataclass

PASSAGE = "Page passage: "
DATES = "Page dates: "
# Only these complete labels are date-check annotations.
WINDOW = "Time window: "
UNDATED = "date not confirmed on the page"
UNREAD = "page was not read within the search limits"
FAILED = "page read failed"
WINDOW_MARKERS = tuple(WINDOW + label for label in (UNDATED, UNREAD, FAILED))
# The passage is selected at this size: seven of eleven available gold passages fit at
# 1,200 characters, four at 650 (search/deep.py).
PASSAGE_CHARS = 1200


@dataclass(frozen=True, slots=True)
class SnippetParts:
    quote: str
    passage: str = ""
    dates: str = ""
    window: str = ""


def _cut(text: str, marker: str, *, last: bool) -> tuple[str, str] | None:
    """The text before and after the marked line, or None when there is none."""
    if not last and text.startswith(marker):
        return "", text[len(marker) :]
    before, found, after = (text.rpartition if last else text.partition)("\n" + marker)
    if found:
        return before, after
    return ("", text[len(marker) :]) if text.startswith(marker) else None


def split(snippet: str) -> SnippetParts:
    """The engine's quote, the page passage and the page dates of one snippet."""
    rest, dates, window = snippet, "", ""
    # The time-window note comes after the dates, which come after the passage; a passage
    # is page text and could hold the words.
    if (cut := _cut(rest, WINDOW, last=True)) and cut[1].startswith((UNDATED, UNREAD, FAILED)):
        rest, window = cut
    if (cut := _cut(rest, DATES, last=True)) is not None:
        rest, dates = cut
    if (cut := _cut(rest, PASSAGE, last=False)) is not None:
        return SnippetParts(cut[0], cut[1], dates, window)
    return SnippetParts(rest, "", dates, window)


def joined(parts: SnippetParts) -> str:
    """The wire form deep search has always written."""
    snippet = parts.quote
    if parts.passage:
        snippet = (snippet + "\n" + PASSAGE + parts.passage).lstrip()
    if parts.dates:
        snippet += "\n" + DATES + parts.dates
    if parts.window:
        snippet = (snippet + "\n" + WINDOW + parts.window).lstrip()
    return snippet
