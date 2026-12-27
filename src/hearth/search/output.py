"""How a search reply reads: header, listings, page passages and engine health."""

import json
from collections.abc import Sequence

from hearth.answers.passages.history import History
from hearth.config import KEENABLE_ENGINE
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
    EMPTY_LANGUAGE,
    FORM_PARTIAL_PREFIX,
    PARTIAL_PREFIX,
    SLOW_PREFIX,
    UNFILTERED_PREFIX,
    coverage_issues,
    engine_choice_note,
)
from hearth.search.parsing import phrase_warning
from hearth.search.previews import LONG_CHARS
from hearth.search.quoted_order import Arranged, arrange, brief
from hearth.search.snippet_parts import DATES, PASSAGE, PASSAGE_CHARS, WINDOW, split
from hearth.search.topic import OFF_TOPIC
from hearth.temporal import RequestPeriod, listing_dates, requested_period
from hearth.tools.caller import arg, words


def _health(engine: EngineHealth) -> str:
    if engine.reason and engine.reason.startswith(EMPTY_LANGUAGE):
        return ": " + _line(engine.reason.replace("try lang", "try " + arg("lang"), 1))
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


def _snippet_lines(snippet: str, quote_chars: int) -> list[str]:
    """The engine's quote, and a deep search's page passage and dates, each bounded alone."""
    parts = split(snippet)
    lines = [f"   {_bounded(_line(parts.quote), quote_chars)}"] if parts.quote else []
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
    quote_chars = LONG_CHARS if KEENABLE_ENGINE in result.engines else 600
    lines.extend(_snippet_lines(result.snippet, quote_chars))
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


def _body(arranged: Arranged, limit: int, seen: History) -> list[str]:
    response = arranged.response
    lines: list[str] = []
    request = requested_period(response.query)
    for index, result in enumerate(response.results, 1):
        if index == arranged.above + 1:
            lines.append(arranged.line)
        below = index > arranged.above
        lines.append(_listing(index, brief(result) if below else result, request))
        if result.document:
            lines.append(aggregate_document(result.document, limit, response.query, seen))
    return lines


def _health_line(response: SearchResponse, *, brief: bool = False) -> str:
    """Every engine's outcome; `brief` counts the engines with nothing to report."""
    facts = [(engine.name, _health(engine)) for engine in response.engines]
    plain = [fact for fact in facts if fact[1] == ": ok"] if brief and len(facts) > 1 else []
    parts = [_line(name) + fact for name, fact in facts if (name, fact) not in plain]
    if plain:
        parts.append(f"{len(plain)} {'others ' if parts else 'engines '}ok")
    if off := engine_choice_note(response):
        parts.insert(0, off)
    health = "; ".join(parts) or "unknown; no engine inventory available"
    return _bounded("Engine health: " + health, 1000)


def _failure(response: SearchResponse) -> str:
    query = _bounded(_line(response.query), 320)
    note = phrase_warning(response.query, ())
    warning = f"Warning: {_bounded(note)}\n" if note else ""
    off = engine_choice_note(response)
    return f"Status: ERROR\n{response.error}\n{warning}Search: {query}" + (
        f"\nEngine health: {off}" if off else ""
    )


def _render(response: SearchResponse, limit: int, seen: History, *, bounded: bool) -> str:
    if response.failed:
        return _failure(response)
    opening, closing = _delimiters("search results")
    arranged = arrange(response)
    response = arranged.response
    body = _body(arranged, limit, seen)
    return "\n".join((_header(response, bounded), opening, *body, closing, _health_line(response)))


def render_search(response: SearchResponse, max_chars_each: int = 6000) -> str:
    return _render(response, max_chars_each, {}, bounded=False)
