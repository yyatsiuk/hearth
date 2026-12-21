"""Apply explicit search constraints to complete, ranked listings before taking the top N."""

import re
from calendar import monthrange
from collections import defaultdict
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime, timedelta
from locale import locale_alias
from urllib.parse import urlsplit

from hearth.models import Document, SearchOptions, SearchResponse, SearchResult, TimeRange
from hearth.search.parsing import (
    SiteFilter,
    phrase_patterns,
    site_content_words,
    site_filter,
    site_word_match,
)
from hearth.search.snippet_parts import DATES, FAILED, UNDATED, UNREAD, WINDOW, mixed_dates, split
from hearth.temporal import StatedPeriod, page_timestamp, search_dates, stated_period
from hearth.text.dates import When, on_read_day, parse_when
from hearth.text.urls import route_fragment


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
    groups: dict[tuple[str, str, str, str], list[tuple[str, int]]] = defaultdict(list)
    for index, result in enumerate(eligible):
        parts = urlsplit(result.url)
        path, locale = parts.path, ""
        if (match := _PREFIX.match(path)) and match[1].lower() in _LOCALES:
            path = match[3]
            locale = "-".join(x.lower() for x in match.groups()[:2] if x)
        # A client-side route is another page of the document, in every language.
        route = route_fragment(parts.fragment)
        groups[parts.netloc.lower(), path, parts.query, route].append((locale, index))

    skipped: set[int] = set()
    for (_, path, _, _), variants in groups.items():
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


def _window_revision(doc: Document) -> tuple[When | None, bool]:
    """Use the main view's witness, and identify a read-day stamp lacking page backing."""
    projected = doc.meta.get("main_window_modified")
    when = parse_when(projected) if projected is not None else page_timestamp(doc, "modified_time")
    if when:
        return when, False
    stamp = parse_when(doc.meta.get("modified_time", ""))
    if stamp and on_read_day(stamp, doc.fetched_at):
        return stamp, True
    return None, False


def page_window(doc: Document | None, start: date, end: date) -> tuple[str, StatedPeriod | None]:
    """Only agreeing page dates decide. A modified timestamp may veto either decision."""
    if doc is None or not doc.ok:
        return UNDATED, None
    dates = tuple(d for d in search_dates(doc) if d.kind in {"Published", "Updated"})
    if not dates:
        return UNDATED, None
    # The reader can omit a revision when later dates occur in the body. The timestamp
    # cannot date a page by itself here, but it still contradicts an old publication.
    when, weak = _window_revision(doc)
    weak_inside = False
    if when and (period := stated_period(when.day)) and all(d.period != period for d in dates):
        kind = "Updated" if weak and all(d.kind != "Updated" for d in dates) else "Modified"
        dates += (StatedPeriod(kind, period),)
        weak_inside = weak and start <= period.first and period.last <= end
    inside = [v for v in dates if start <= v.period.first and v.period.last <= end]
    outside = [v for v in dates if v.period.last < start or v.period.first > end]
    if len(outside) == len(dates):
        return "outside", None
    if len(inside) == len(dates):
        return "inside", dates[0]
    # The weak clock can prevent exclusion. Only a supported inside date warrants
    # printing the conflicting dates or confirming the window on its own.
    if inside and outside and not (weak_inside and len(inside) == 1):
        witnesses = (inside[0], outside[0])
        return ", ".join(
            f"{d.kind.lower()} {d.period.label}" for d in dates if d in witnesses
        ), None
    return UNDATED, None


def restrict_time(
    results: tuple[SearchResult, ...],
    window: TimeRange,
    documents: Mapping[str, Document] | None,
    *,
    date_gaps: Mapping[str, str] | None = None,
    today: date | None = None,
) -> tuple[tuple[SearchResult, ...], int]:
    """Keep confirmed pages first and all other surviving rows in their original order."""
    end = today or datetime.now(UTC).date()
    start = window_start(window, end)
    inside, unconfirmed = [], []
    outside = 0
    for result in results:
        doc = documents.get(result.url) if documents is not None else None
        verdict, dated = page_window(doc, start, end)
        if verdict == "outside":
            outside += 1
        elif dated is None:
            if verdict == UNDATED and documents is not None:
                verdict = (date_gaps or {}).get(result.url, _label(doc))
            unconfirmed.append(_unconfirmed(result, verdict, start, end))
        elif dated.kind == "Published":
            inside.append(result.model_copy(update={"published": dated.period.label}))
        else:
            line = DATES + dated.label
            snippet = result.snippet
            if not result.page or split(snippet).dates.partition(" · ")[0] != dated.label:
                snippet = (snippet + "\n" + line).lstrip()
            inside.append(result.model_copy(update={"snippet": snippet}))
    return (*inside, *unconfirmed), outside


def top_settled(
    rows: tuple[SearchResult, ...], window: TimeRange, limit: int, *, asked: frozenset[str]
) -> Callable[[Mapping[str, Document | None]], bool]:
    """Whether `restrict_time` already fixes its first `limit` rows, whatever reads are still out.

    It lists the confirmed rows first, in rank order, so `limit` of them ahead of every unfinished
    read leave nothing a later read can change: it can only add a row behind them. A row nobody
    asked about is final (shown unread). `finished` maps each read that ended to its document,
    or to None when it raised. Only valid when nothing after the date check reorders the rows
    or reaches past them (quoted phrases, a backfill after full reads).
    """
    verdicts: dict[tuple[str, date], bool] = {}

    def settled(finished: Mapping[str, Document | None]) -> bool:
        end = datetime.now(UTC).date()
        start = window_start(window, end)
        confirmed = 0
        for row in rows:
            url = row.url
            if url not in asked:
                continue
            if url not in finished:
                return False
            if (url, end) not in verdicts:
                verdicts[url, end] = page_window(finished[url], start, end)[1] is not None
            confirmed += verdicts[url, end]
            if confirmed == limit:
                return True
        return False

    return settled


def _label(doc: Document | None) -> str:
    if doc is None:
        return UNREAD
    return UNDATED if doc.ok else FAILED


def window_notes(
    shown: tuple[SearchResult, ...],
    outside: int,
    window: TimeRange,
    *,
    today: date | None = None,
    query: str = "",
) -> tuple[str, ...]:
    """Count the final reply, including any dated publisher record added after search."""
    end = today or datetime.now(UTC).date()
    labels = [split(r.snippet).window.partition(";")[0].removesuffix(".") for r in shown]
    undated, unread, failed = (labels.count(label) for label in (UNDATED, UNREAD, FAILED))
    mixed = sum(mixed_dates(label) for label in labels)
    inside = len(shown) - undated - unread - failed - mixed
    # A quoted match can precede a dated partial match. Only describe the actual order.
    follows = not undated or not phrase_patterns(query) or "" not in labels[labels.index(UNDATED) :]
    notes = _window_notes(inside, undated, outside, window_start(window, end), end, follows=follows)
    if mixed:
        noun = "result has" if mixed == 1 else "results have"
        notes.append(f"{mixed} {noun} conflicting page dates.")
    if unread:
        noun = "page was" if unread == 1 else "pages were"
        notes.append(f"{unread} {noun} not read within the search limits.")
    if failed:
        noun = "page read" if failed == 1 else "page reads"
        notes.append(f"{failed} {noun} failed.")
    return (" ".join(notes),) if notes else ()


def _unconfirmed(result: SearchResult, label: str, start: date, end: date) -> SearchResult:
    """Name the engine date only when it falls wholly inside the window."""
    stated = stated_period(result.engine_date) if result.engine_date else None
    note = "."
    if not mixed_dates(label) and stated and start <= stated.first and stated.last <= end:
        note = f"; the search engine's date is {stated.label}."
    snippet = (result.snippet + "\n" + WINDOW + label + note).lstrip()
    return result.model_copy(
        update={
            "snippet": snippet,
            "engine_date": None,
            "published": None if mixed_dates(label) else result.published,
        }
    )


def _window_notes(
    inside: int, unconfirmed: int, outside: int, start: date, end: date, *, follows: bool
) -> list[str]:
    span = f"{start} to {end} UTC"
    notes = []
    if inside:
        noun = "1 result has a page date" if inside == 1 else f"{inside} results have a page date"
        notes.append(f"{noun} inside {span}.")
    if unconfirmed:
        one = unconfirmed == 1
        text = "1 result could not be dated" if one else f"{unconfirmed} results could not be dated"
        if inside and follows:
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
        window, day, dropped, position = response.window_check or (
            options.time_range,
            datetime.now(UTC).date(),
            0,
            0,
        )
        notes = window_notes(response.results, dropped, window, today=day, query=response.query)
        warnings = response.warnings
        response = response.model_copy(
            update={"warnings": (*warnings[:position], *notes, *warnings[position:])}
        )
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
