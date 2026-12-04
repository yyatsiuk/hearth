"""Search replies with a shared, display-only budget and passage history."""

import json
import re
from collections.abc import Sequence

from hearth.answers.passages.history import History
from hearth.models import (
    EngineHealth,
    PageRead,
    SearchResponse,
    SearchResult,
)
from hearth.output.document import aggregate_document
from hearth.output.reply_text import _bounded, _delimiters, _line
from hearth.reading.timing import HOST_QUEUE, READER_QUEUE
from hearth.search.health import (
    FORM_PARTIAL_PREFIX,
    PARTIAL_PREFIX,
    SLOW_PREFIX,
    UNFILTERED_PREFIX,
    coverage_issues,
    engine_choice_note,
)
from hearth.search.snippet_parts import DATES, PASSAGE, PASSAGE_CHARS, WINDOW, split
from hearth.search.topic import OFF_TOPIC
from hearth.temporal import RequestPeriod, listing_dates, requested_period
from hearth.tools.caller import arg, notice_budget, words


def _health(engine: EngineHealth) -> str:
    if engine.reason == OFF_TOPIC:
        # It answered, with pages about something else (search/topic.py).
        return f": {OFF_TOPIC}"
    if (
        engine.ok
        and engine.reason
        and engine.reason.startswith(
            (SLOW_PREFIX, PARTIAL_PREFIX, FORM_PARTIAL_PREFIX, UNFILTERED_PREFIX)
        )
    ):
        return f": {_line(engine.reason)}"
    if not engine.ok:
        return f": unresponsive ({_line(engine.reason or 'unknown')})"
    return f": ok ({_line(engine.reason)})" if engine.reason else ": ok"


_DEEP_GAPS = {
    HOST_QUEUE: "not requested while waiting for hearth's host admission",
    READER_QUEUE: "not requested because hearth's readers were busy",
    "site_started": "unfinished after site work began",
    "unknown_phase": "unfinished at the deadline",
}


def _page_read(page: PageRead) -> str:
    """What a deep search found when it read the page, so an agent can skip a dead link."""
    if page.reason in _DEEP_GAPS:
        return f"Deep read: {_DEEP_GAPS[page.reason]}"
    if page.status == "ok" and page.reason is None:
        return f"Page: read, {page.words:,} words"
    if page.status == "ok":
        return f"Page: nearly empty, {page.words:,} words"
    reason = f" ({_line(page.reason)})" if page.reason else ""
    return f"Page: unreadable, {page.status}{reason}"


def _snippet_lines(snippet: str) -> list[str]:
    """The engine's quote, and a deep search's page passage and dates, each bounded alone."""
    parts = split(snippet)
    lines = [f"   {_bounded(_line(parts.quote), 600)}"] if parts.quote else []
    if parts.passage:
        passage = _bounded(_line(parts.passage), PASSAGE_CHARS)
        lines.append(f"   {PASSAGE}{passage}")
    if parts.dates:
        # A few labels hearth wrote itself (deep.annotate); kept whole.
        lines.append(f"   {DATES}{_line(parts.dates)}")
    if parts.window:
        # Written by restrict_time: a fixed sentence and at most one date.
        lines.append(f"   {WINDOW}{_line(parts.window)}")
    return lines


def _listing(index: int, result: SearchResult, request: RequestPeriod | None) -> str:
    details: list[str] = []
    period, dated = listing_dates(result)
    if dated:
        details.append(dated.label)
    if period and (period.explicit or (request and period.period.label not in result.title)):
        details.append(period.label)
    if request and (stated := period or dated) and (note := request.note(stated)):
        details.append(note)
    if result.page:
        details.append(_page_read(result.page))
    lines = [f"{index}. {_bounded(_line(result.title), 320)}", f"   {_bounded(_line(result.url))}"]
    lines.extend(_snippet_lines(result.snippet))
    if details:
        lines.append("   " + _bounded(" · ".join(details)))
    return "\n".join(lines)


def format_warning(text: str) -> str:
    if text.startswith("Deep search read "):
        text = text.replace(
            "Use scrape on queued URLs separately.",
            words(
                "Use scrape on queued URLs separately.",
                "Run hearth scrape URL for each queued URL.",
            ),
        )
    for phrase in ("Try a lang value,", "Try a different lang value,"):
        if phrase in text:
            text = text.replace(phrase, phrase.replace("lang", arg("lang")))
    return _line(text)


def _coverage_warning(response: SearchResponse) -> str:
    issues = coverage_issues(response)
    return "WARNING: search is degraded; " + "; ".join(issues) + "." if issues else ""


def _reported_search(response: SearchResponse) -> dict[str, object]:
    if not response.failed and (warning := _coverage_warning(response)):
        response = response.model_copy(update={"warnings": (warning, *response.warnings)})
    data = response.with_engine_ranks()
    if response.failed:
        data["status"] = "error"
    if response.disabled_engines:
        data["disabled_engines"] = list(response.disabled_engines)
    return data


def render_search_json(response: SearchResponse | Sequence[SearchResponse]) -> str:
    report = (
        _reported_search(response)
        if isinstance(response, SearchResponse)
        else tuple(_reported_search(item) for item in response)
    )
    return json.dumps(report, indent=2, ensure_ascii=False)


def _header(response: SearchResponse, bounded: bool) -> str:
    lines: list[str] = []
    warning = _coverage_warning(response)
    if warning:
        lines.append(warning)
    lines.extend(_bounded(f"Warning: {format_warning(w)}") for w in response.warnings)
    lines.append(
        f"Search: {_bounded(_line(response.query), 320)}" + (" (cached)" if response.cached else "")
    )
    if not response.results:
        lines.append("Zero results.")
    header = "\n".join(lines)
    if bounded and len(header) > 1000:
        warnings = " ".join(format_warning(w) for w in response.warnings)[:400]
        header = (
            (warning + "\n" if warning else "")
            + (f"Warning: {warnings}\n" if warnings else "")
            + f"Search: {_line(response.query)[:500]} (header truncated)"
        )
    return header


def _body(response: SearchResponse, limit: int, seen: History, room: int | None) -> list[str]:
    lines: list[str] = []
    marker = "TRUNCATED: search results exceeded the batch output budget."
    request = requested_period(response.query)
    for index, result in enumerate(response.results, 1):
        listing = _listing(index, result, request)
        if room is not None:
            if len(listing) + len(marker) + 2 > room:
                # A partial listing can lose its window verdict at the end of the snippet.
                if not (
                    split(result.snippet).window
                    or response.window_check is not None
                    or any(
                        re.match(r"^\d+ results? (?:has|have) a page date inside \d{4}-", w)
                        for w in response.warnings
                    )
                ):
                    lines.append(listing[: max(0, room - len(marker) - 2)])
                lines.append(marker)
                break
            room -= len(listing) + 1
        lines.append(listing)
        if result.document:
            if room is None:
                lines.append(aggregate_document(result.document, limit, response.query, seen))
                continue
            # Commit history only after the complete page and its delimiters fit in the reply.
            available = room - len(marker) - 2
            size = min(limit, available)
            while size > 0:
                history = seen.copy()
                with notice_budget():
                    cost = len(aggregate_document(result.document, size, response.query, history))
                if cost <= available:
                    history = seen.copy()
                    page = aggregate_document(result.document, size, response.query, history)
                    cost = max(cost, len(page))
                if cost <= available:
                    lines.append(page)
                    seen.update(history)
                    room -= cost + 1
                    break
                size = min(size // 2, size - (cost - available))
            else:
                lines.append(marker)
                break
    return lines


def _render(response: SearchResponse, limit: int, seen: History, budget: int | None) -> str:
    off = engine_choice_note(response)
    if response.failed:
        query = _bounded(_line(response.query), 320)
        return f"Status: ERROR\n{response.error}\nSearch: {query}" + (
            f"\nEngine health: {off}" if off else ""
        )
    header = _header(response, budget is not None)
    opening, closing = _delimiters("search results")
    health = "; ".join(_line(e.name) + _health(e) for e in response.engines)
    if off:
        health = "; ".join(filter(None, (off, health)))
    health = _bounded(
        "Engine health: " + (health or "unknown; no engine inventory available"), 1000
    )
    room = None
    if budget:
        with notice_budget():
            head_size = max(len(header), len(_header(response, True)))
        room = budget - head_size - sum(map(len, (opening, closing, health))) - 3
    return "\n".join((header, opening, *_body(response, limit, seen, room), closing, health))


def render_search(response: SearchResponse, max_chars_each: int = 6000) -> str:
    return _render(response, max_chars_each, {}, None)


def render_batch_search(responses: Sequence[SearchResponse], max_chars_each: int = 6000) -> str:
    """Keep every query's health visible while limiting the whole batch to 60,000 chars."""
    if responses and all(
        r.failed and not r.disabled_engines and r.error == responses[0].error for r in responses
    ):
        return f"Status: ERROR\n{responses[0].error}"
    seen: History = {}
    return "\n\n".join(
        _render(r, max_chars_each, seen, 59_000 // len(responses)) for r in responses
    )
