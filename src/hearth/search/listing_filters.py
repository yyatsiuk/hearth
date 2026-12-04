"""Apply explicit search constraints to complete, ranked listings before taking the top N."""

import re
from calendar import monthrange
from collections import defaultdict
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from locale import locale_alias
from urllib.parse import urlsplit

from hearth.models import Document, SearchOptions, SearchResponse, SearchResult, TimeRange
from hearth.search.deep import timed_out
from hearth.search.health import returned_count
from hearth.search.parsing import SiteFilter, site_content_words, site_filter, site_word_match
from hearth.search.snippet_parts import DATES, FAILED, UNDATED, UNREAD, WINDOW, split
from hearth.temporal import StatedPeriod, search_dates, stated_period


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


# R02: /docs/tasks/... and /ja/docs/tasks/... are translations of the same manual.
# A two-letter directory alone (for example /v1 or /go) is insufficient evidence.
_LOCALES = frozenset(k.partition("_")[0] for k in locale_alias if len(k.partition("_")[0]) == 2)
_PREFIX = re.compile(r"^/([a-z]{2})(?:-([a-zA-Z]{2,4}))?(/.+)$", re.I)


def site_listings(
    query: str, results: tuple[SearchResult, ...], site: SiteFilter, *, lang: str | None = None
) -> tuple[SearchResult, ...]:
    if not site.active:
        return results
    terms = site_content_words(query)
    preferred = (lang or "").lower()
    eligible = [r for r in results if not terms or site_word_match(r, terms)]
    if not site.explicit:
        return tuple(eligible)
    groups: dict[tuple[str, str, str], list[tuple[str, int]]] = defaultdict(list)
    for index, result in enumerate(eligible):
        parts = urlsplit(result.url)
        path, locale = parts.path, ""
        if (match := _PREFIX.match(path)) and match[1].lower() in _LOCALES:
            path = match[3]
            locale = "-".join(x.lower() for x in match.groups()[:2] if x)
        groups[parts.netloc.lower(), path, parts.query].append((locale, index))

    skipped: set[int] = set()
    for (_, path, _), variants in groups.items():
        locales = {locale for locale, _ in variants if locale}
        # /it/support can be an IT department. Require a docs tree, a language-region
        # tag, or two different locale prefixes naming exactly the same page.
        if len(variants) < 2 or not (
            path.startswith("/docs/")
            or any("-" in locale for locale in locales)
            or len(locales) > 1
        ):
            continue
        _, selected = min(variants, key=lambda pair: _locale_preference(pair[0], preferred))
        first = variants[0][1]
        eligible[first] = eligible[selected]
        skipped.update(index for _, index in variants[1:])
    return tuple(result for i, result in enumerate(eligible) if i not in skipped)


def _locale_preference(locale: str, preferred: str) -> tuple[bool, bool, bool]:
    # Keep the first slot and choose the requested locale, then the default path.
    return locale != preferred, not locale or locale != preferred.partition("-")[0], bool(locale)


def page_date(doc: Document | None) -> StatedPeriod | None:
    # An update can stand in only when the page gives no publication date.
    dates = search_dates(doc) if doc and doc.ok else ()
    return next((v for v in dates if v.kind in {"Published", "Updated"}), None)


def restrict_time(
    results: tuple[SearchResult, ...],
    window: TimeRange,
    documents: Mapping[str, Document],
    *,
    gaps: Mapping[str, str] | None = None,
    today: date | None = None,
) -> tuple[tuple[SearchResult, ...], int]:
    """Rank confirmed, read-undated and unchecked rows, preserving rank within each group."""
    end = today or datetime.now(UTC).date()
    start = window_start(window, end)
    inside, undated, unchecked = [], [], []
    outside = 0
    for result in results:
        doc = documents.get(result.url)
        gap = (gaps or {}).get(result.url)
        if doc is None or not doc.ok or gap:
            failed = gap in {"rate_limited", "read_failed"} or (
                doc is not None and not gap and not timed_out(doc)
            )
            label = FAILED if failed else UNREAD
            unchecked.append(_unconfirmed(result, label, start, end))
            continue
        dated = page_date(doc)
        if dated and (dated.period.first > end or dated.period.last < start):
            outside += 1
        elif dated is None or dated.period.first < start or dated.period.last > end:
            undated.append(_unconfirmed(result, UNDATED, start, end))
        elif dated.kind == "Published":
            inside.append(result.model_copy(update={"published": dated.period.label}))
        else:
            inside.append(_updated(result, dated))
    return (*inside, *undated, *unchecked), outside


def window_notes(
    shown: tuple[SearchResult, ...],
    outside: int,
    window: TimeRange,
    limit: int,
    *,
    today: date | None = None,
) -> tuple[str, ...]:
    """Count the final reply, including any dated publisher record added after search."""
    end = today or datetime.now(UTC).date()
    labels = [split(r.snippet).window.partition(";")[0].removesuffix(".") for r in shown]
    undated, unread, failed = (labels.count(label) for label in (UNDATED, UNREAD, FAILED))
    inside = len(shown) - undated - unread - failed
    notes = _window_notes(inside, undated, outside, window_start(window, end), end)
    if unread:
        noun = "page was" if unread == 1 else "pages were"
        notes.append(f"{unread} {noun} not read within the search limits.")
    if failed:
        noun = "page read" if failed == 1 else "page reads"
        notes.append(f"{failed} {noun} failed.")
    if outside and len(shown) < limit:
        notes.append(returned_count(len(shown), limit) + ".")
    return (" ".join(notes),) if notes else ()


def _updated(result: SearchResult, dated: StatedPeriod) -> SearchResult:
    if result.page and split(result.snippet).dates.partition(" · ")[0] == dated.label:
        return result
    snippet = (result.snippet + "\n" + DATES + dated.label).lstrip()
    return result.model_copy(update={"snippet": snippet})


def _unconfirmed(result: SearchResult, label: str, start: date, end: date) -> SearchResult:
    """Name the engine date only when it falls wholly inside the window."""
    stated = stated_period(result.engine_date) if result.engine_date else None
    note = "."
    if stated and start <= stated.first and stated.last <= end:
        note = f"; the search engine's date is {stated.label}."
    snippet = (result.snippet + "\n" + WINDOW + label + note).lstrip()
    return result.model_copy(update={"snippet": snippet, "engine_date": None})


def _window_notes(inside: int, unconfirmed: int, outside: int, start: date, end: date) -> list[str]:
    span = f"{start} to {end} UTC"
    notes = []
    if inside:
        noun = "1 result has a page date" if inside == 1 else f"{inside} results have a page date"
        notes.append(f"{noun} inside {span}.")
    if unconfirmed:
        one = unconfirmed == 1
        text = "1 result could not be dated" if one else f"{unconfirmed} results could not be dated"
        if inside:
            text += f" and {'follows' if one else 'follow'} {'it' if inside == 1 else 'them'}"
        notes.append(text + ".")
    if outside:
        noun = "1 result was" if outside == 1 else f"{outside} results were"
        notes.append(f"{noun} dropped for a page date outside {span}.")
    return notes


def final_filter_notes(response: SearchResponse, options: SearchOptions) -> SearchResponse:
    """Report the final date groups and suggest widening a site search that found no match."""
    if options.time_range and (
        response.window_check is not None or any(r.published for r in response.results)
    ):
        day, dropped = response.window_check or (datetime.now(UTC).date(), 0)
        notes = window_notes(
            response.results, dropped, options.time_range, options.max_results, today=day
        )
        response = response.model_copy(update={"warnings": (*notes, *response.warnings)})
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
