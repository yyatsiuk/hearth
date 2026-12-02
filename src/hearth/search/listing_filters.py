"""Apply explicit search constraints to complete, ranked listings before taking the top N."""

from calendar import monthrange
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta

from hearth.models import Document, SearchOptions, SearchResponse, SearchResult, TimeRange
from hearth.search.parsing import SiteFilter, site_content_words, site_filter, site_word_match
from hearth.snippet_parts import DATES, split
from hearth.temporal import search_dates


def window_start(window: TimeRange, today: date) -> date:
    """Inclusive UTC calendar dates. Clamp a missing anniversary to the month's last day."""
    if window in {"day", "week"}:
        return today - timedelta(days=1 if window == "day" else 7)
    if window == "year":
        year, month = today.year - 1, today.month
    else:
        previous = today.replace(day=1) - timedelta(days=1)
        year, month = previous.year, previous.month
    return date(year, month, min(today.day, monthrange(year, month)[1]))


def site_listings(
    query: str, results: tuple[SearchResult, ...], site: SiteFilter
) -> tuple[SearchResult, ...]:
    if site.active and (terms := site_content_words(query)):
        return tuple(r for r in results if site_word_match(r, terms))
    return results


def restrict_time(
    results: tuple[SearchResult, ...],
    window: TimeRange,
    documents: Mapping[str, Document],
    *,
    today: date | None = None,
) -> tuple[tuple[SearchResult, ...], tuple[str, ...]]:
    """An index date, a subject period or an HTTP cache date cannot date the page."""
    end = today or datetime.now(UTC).date()
    start = window_start(window, end)
    kept = []
    unknown = outside = 0
    for result in results:
        doc = documents.get(result.url)
        dates = search_dates(doc) if doc and doc.ok else ()
        # A new edit to an old article does not make it newly published. Use a
        # labelled update only if the page has no publication date.
        dated = next((v for v in dates if v.kind in {"Published", "Updated"}), None)
        if dated is None:
            unknown += 1
        elif dated.period.first > end or dated.period.last < start:
            outside += 1
        elif dated.period.first < start or dated.period.last > end:
            # A bare year that overlaps the week cannot establish the page is from this week.
            unknown += 1
        elif dated.kind == "Published":
            kept.append(result.model_copy(update={"published": dated.period.label}))
        else:
            line = DATES + dated.label
            snippet = result.snippet
            if not result.page or split(snippet).dates.partition(" · ")[0] != dated.label:
                snippet = (snippet + "\n" + line).lstrip()
            kept.append(result.model_copy(update={"snippet": snippet}))
    notes = []
    for count, reason in (
        (unknown, "without a verified page date in the requested window"),
        (outside, f"with a page date outside {start} to {end} UTC"),
    ):
        if count:
            notes.append(f"Dropped {count} {'result' if count == 1 else 'results'} {reason}.")
    return tuple(kept), tuple(notes)


def final_filter_notes(response: SearchResponse, options: SearchOptions) -> SearchResponse:
    """Suggest widening a site search only if the final answer has no matching page."""
    if response.results or not any(e.ok for e in response.engines):
        return response
    site = site_filter(response.query, options.site)
    if not site.active or not site_content_words(response.query):
        return response
    where = " in the requested time window" if options.time_range else ""
    note = (
        f"No page of {' or '.join(site.hosts)} matched the query words{where}. "
        "Try the same search without the site restriction."
    )
    return response.model_copy(update={"warnings": (*response.warnings, note)})
