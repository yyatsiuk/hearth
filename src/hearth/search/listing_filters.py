"""Apply explicit search constraints to complete, ranked listings before taking the top N."""

import re
from calendar import monthrange
from collections import defaultdict
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from locale import locale_alias
from urllib.parse import urlsplit

from hearth.models import Document, SearchOptions, SearchResponse, SearchResult, TimeRange
from hearth.search.parsing import SiteFilter, site_content_words, site_filter, site_word_match
from hearth.search.snippet_parts import DATES, WINDOW, split
from hearth.temporal import search_dates, stated_period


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


def restrict_time(
    results: tuple[SearchResult, ...],
    window: TimeRange,
    documents: Mapping[str, Document],
    *,
    today: date | None = None,
) -> tuple[tuple[SearchResult, ...], tuple[str, ...]]:
    """Order by the evidence for the window; drop a result only on a page date outside it.

    An index date, a subject period or an HTTP cache date cannot date the page. Results whose
    page date lies inside the window come first, in rank order. A result whose date could not
    be confirmed (not read, a failed read, no date on the page, a period that straddles the
    window) follows them in rank order with a line saying so: a read budget or a page that
    prints no date is no reason to hide a page that may match.
    """
    end = today or datetime.now(UTC).date()
    start = window_start(window, end)
    inside: list[SearchResult] = []
    unconfirmed: list[SearchResult] = []
    outside = 0
    for result in results:
        doc = documents.get(result.url)
        dates = search_dates(doc) if doc and doc.ok else ()
        # A new edit to an old article does not make it newly published. Use a
        # labelled update only if the page has no publication date.
        dated = next((v for v in dates if v.kind in {"Published", "Updated"}), None)
        if dated is not None and (dated.period.first > end or dated.period.last < start):
            outside += 1
        elif dated is None or dated.period.first < start or dated.period.last > end:
            # A bare year that overlaps the week cannot establish the page is from this week.
            unconfirmed.append(_unconfirmed(result, start, end))
        elif dated.kind == "Published":
            inside.append(result.model_copy(update={"published": dated.period.label}))
        else:
            line = DATES + dated.label
            snippet = result.snippet
            if not result.page or split(snippet).dates.partition(" · ")[0] != dated.label:
                snippet = (snippet + "\n" + line).lstrip()
            inside.append(result.model_copy(update={"snippet": snippet}))
    return (*inside, *unconfirmed), _window_notes(
        len(inside), len(unconfirmed), outside, start, end
    )


def read_order(
    results: tuple[SearchResult, ...],
    window: TimeRange,
    unfiltered: frozenset[str],
    *,
    today: date | None = None,
) -> tuple[SearchResult, ...]:
    """The order in which a time window spends its page reads: those most likely to confirm a date.

    First the results that an engine which applied the window returned, or that carry an
    engine date wholly inside it; then every other result. Each group keeps its rank order.
    Engines asked without the window (they cannot filter) supply old pages as readily as new
    ones, and their good ranks would otherwise take the whole read budget.
    """
    if not unfiltered:
        return results
    end = today or datetime.now(UTC).date()
    start = window_start(window, end)

    def promising(result: SearchResult) -> bool:
        if any(engine not in unfiltered for engine in result.engines):
            return True
        stated = stated_period(result.engine_date) if result.engine_date else None
        return bool(stated and start <= stated.first and stated.last <= end)

    return (
        *(r for r in results if promising(r)),
        *(r for r in results if not promising(r)),
    )


def _unconfirmed(result: SearchResult, start: date, end: date) -> SearchResult:
    """The result, unchanged but for one line: its date was not confirmed on the page.

    The search engine's own date is named only when it falls inside the window. It never
    moves the result into the dated group.
    """
    stated = stated_period(result.engine_date) if result.engine_date else None
    note = "."
    if stated and start <= stated.first and stated.last <= end:
        note = f"; the search engine's date is {stated.label}."
    snippet = (result.snippet + "\n" + WINDOW + note).lstrip()
    return result.model_copy(update={"snippet": snippet, "engine_date": None})


def _window_notes(
    inside: int, unconfirmed: int, outside: int, start: date, end: date
) -> tuple[str, ...]:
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
    return tuple(notes)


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
