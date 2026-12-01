"""Apply explicit search constraints to complete, ranked listings before taking the top N."""

import re
from calendar import monthrange
from datetime import UTC, date, datetime, timedelta

from hearth.models import SearchOptions, SearchResponse, SearchResult, TimeRange
from hearth.search.parsing import SiteFilter, site_content_words, site_filter, site_word_match
from hearth.temporal import listing_dates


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


def _in_window(result: SearchResult, start: date, end: date) -> SearchResult | None:
    # The renderer's Date, including its precedence over a snippet prefix. A year in
    # a path is a listing period; Published/Updated/Page dates have their own labels.
    _, stated = listing_dates(result)
    if stated is None and result.published:
        # The renderer otherwise prints even a malformed raw engine date verbatim.
        # Try an ordinal day, then leave unknown metadata undated. Recheck because a
        # leading snippet date becomes visible once the unusable field is gone.
        ordinal = re.sub(r"(?i)\b(\d{1,2})(?:st|nd|rd|th)\b", r"\1", result.published)
        if ordinal != result.published:
            result = result.model_copy(update={"published": ordinal})
            _, stated = listing_dates(result)
        if stated is None:
            result = result.model_copy(update={"published": None})
            _, stated = listing_dates(result)
    if (
        stated
        and stated.kind == "Date"
        and (stated.period.last < start or stated.period.first > end)
    ):
        return None
    return result


def restrict_listings(
    query: str,
    options: SearchOptions,
    results: tuple[SearchResult, ...],
    site: SiteFilter,
    *,
    today: date | None = None,
) -> tuple[tuple[SearchResult, ...], tuple[str, ...]]:
    notes: list[str] = []
    if site.active and (terms := site_content_words(query)):
        results = tuple(r for r in results if site_word_match(r, terms))
    if options.time_range:
        end = today or datetime.now(UTC).date()
        start = window_start(options.time_range, end)
        kept = tuple(row for r in results if (row := _in_window(r, start, end)) is not None)
        if dropped := len(results) - len(kept):
            noun = "result" if dropped == 1 else "results"
            notes.append(f"Dropped {dropped} {noun} with Date outside {start} to {end} UTC.")
        results = kept
    return results, tuple(notes)


def final_filter_notes(response: SearchResponse, options: SearchOptions) -> SearchResponse:
    """State the final shortfall once, after comparisons and publisher lookups."""
    if len(response.results) >= options.max_results or not any(e.ok for e in response.engines):
        return response
    notes = []
    if (
        not response.results
        and (site := site_filter(response.query, options.site)).active
        and site_content_words(response.query)
    ):
        where = " in the requested time window" if options.time_range else ""
        notes.append(
            f"No page of {' or '.join(site.hosts)} matched the query words{where}. "
            "Try the same search without the site restriction."
        )
    if options.time_range:
        notes.append(f"Showing {len(response.results)} of {options.max_results} requested.")
    return (
        response.model_copy(update={"warnings": (*response.warnings, *notes)})
        if notes
        else response
    )
