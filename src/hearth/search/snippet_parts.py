"""A deep-search result's snippet: the engine's quote, then what reading the page added.

Deep search (search/deep.py) appends the page passage and the page dates to a result's
snippet on marked lines. The wire format, cache and eval scorer use that one field.
The reply gives the quote, passage and dates separate lines and size limits so a long
quote cannot displace the other two (search_output.py).
"""

import re
from dataclasses import dataclass

PASSAGE = "Page passage: "
DATES = "Page dates: "
# Only these complete labels are date-check annotations.
WINDOW = "Time window: "
UNDATED = "date not confirmed on the page"
UNREAD = "page was not read within the search limits"
FAILED = "page read failed"
_DATE = r"[0-9]{4}(?:-[0-9]{2}){0,2}"
_PERIOD = rf"{_DATE}(?: to {_DATE})?"
_MIXED = rf"(?:published {_PERIOD}, (?:updated|modified)|updated {_PERIOD}, modified) {_PERIOD}"
_VERDICT = re.compile(
    r"(?:\A|\n)"
    + WINDOW
    + "("
    + "|".join((UNDATED, UNREAD, FAILED, _MIXED))
    + r")(; the search engine's date is [0-9]{4}(?:-[0-9]{2}){0,2}\.|\.)\Z"
)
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
    if text.startswith(marker):
        return "", text[len(marker) :]
    before, found, after = (text.rpartition if last else text.partition)("\n" + marker)
    return (before, after) if found else None


def mixed_dates(label: str) -> bool:
    return label.startswith(("published ", "updated "))


def source_text(text: str) -> str:
    """Indent a source's literal verdict line so only the reader can append one."""
    if match := _VERDICT.search(text):
        return text[: match.start()] + " " + match[0].lstrip("\n")
    return text


def topic_snippet(snippet: str) -> str:
    """Read status is display text. Keep the same words for topic and coverage checks."""
    if match := _VERDICT.search(snippet):
        return snippet[: match.start(1)] + UNDATED + match[2]
    return snippet


def split(snippet: str) -> SnippetParts:
    """The engine's quote, the page passage and the page dates of one snippet."""
    rest, dates, window = snippet, "", ""
    # The time-window note comes after the dates, which come after the passage; a passage
    # is page text and could hold the words.
    if verdict := _VERDICT.search(rest):
        rest, window = rest[: verdict.start()], verdict[1] + verdict[2]
    if (cut := _cut(rest, DATES, last=True)) is not None:
        rest, dates = cut
    if (cut := _cut(rest, PASSAGE, last=False)) is not None:
        return SnippetParts(cut[0], cut[1], dates, window)
    return SnippetParts(rest, "", dates, window)


def joined(parts: SnippetParts) -> str:
    """The wire form deep search has always written."""
    snippet = parts.quote
    if parts.passage:
        snippet = (snippet + "\n" + PASSAGE + source_text(parts.passage)).lstrip()
    if parts.dates:
        snippet += "\n" + DATES + parts.dates
    if parts.window:
        snippet = (snippet + "\n" + WINDOW + parts.window).lstrip()
    return snippet
