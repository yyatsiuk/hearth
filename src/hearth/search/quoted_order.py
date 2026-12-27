"""Under a quoted search, the order and length in which a text reply shows the results.

Engines answer a quoted search with pages that hold only some of its words. Unmarked, they read
as hits and take as much room as the hits. The results that show every quoted phrase come first,
one line divides them from the rest, and the rest are listed briefly. Nothing is dropped, and
the JSON reply keeps the response as it is.
"""

from dataclasses import dataclass

from hearth.models import SearchResponse, SearchResult
from hearth.output.reply_text import _bounded, _line
from hearth.search.parsing import missing_phrase, phrase_names, phrase_patterns, phrase_warning
from hearth.search.snippet_parts import SnippetParts, joined, split

BELOW_QUOTE = 160


@dataclass(frozen=True)
class Arranged:
    """A response in the order its reply shows it. `above` counts the results over `line`."""

    response: SearchResponse
    above: int
    line: str = ""


def _shows(result: SearchResult, query: str) -> bool:
    """Every phrase is in the title, address, quote, passage or read page, each judged alone."""
    parts = split(result.snippet)
    page = result.document.markdown if result.document and result.document.ok else ""
    texts = (parts.quote, parts.passage, page)
    return all(
        any(not missing_phrase((phrase,), result.title, text, result.url) for text in texts)
        for phrase in phrase_patterns(query)
    )


def arrange(response: SearchResponse) -> Arranged:
    everything = Arranged(response, len(response.results))
    if response.failed or not phrase_patterns(response.query):
        return everything
    shows = [_shows(result, response.query) for result in response.results]
    if not any(shows):
        return everything
    # A page's text can hold what no listing does; the warning would then be untrue.
    stale = phrase_warning(response.query, ())
    ordered = sorted(zip(shows, response.results, strict=True), key=lambda pair: not pair[0])
    shown = response.model_copy(
        update={
            "results": tuple(result for _, result in ordered),
            "warnings": tuple(w for w in response.warnings if w != stale),
        }
    )
    above = sum(shows)
    if above == len(shows):
        return Arranged(shown, above)
    names = phrase_names(response.query)
    every = "all " if len(names) > 1 else ""
    line = (
        f"The results below do not show {every}the quoted words "
        f"{_bounded(', '.join(names), 320)}; the pages may still hold them."
    )
    return Arranged(shown, above, line)


def brief_parts(parts: SnippetParts) -> SnippetParts:
    """What a result under the line keeps: a short quote and its date facts, no passage."""
    quote = _bounded(_line(parts.quote), BELOW_QUOTE) if parts.quote else ""
    return SnippetParts(quote, "", parts.dates, parts.window)


def brief(result: SearchResult) -> SearchResult:
    return result.model_copy(update={"snippet": joined(brief_parts(split(result.snippet)))})
