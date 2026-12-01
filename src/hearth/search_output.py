"""Search replies with a shared, display-only budget and passage history."""

from collections.abc import Sequence

from hearth.caller import arg, notice_budget, words
from hearth.document_output import _bounded, _delimiters, _line, aggregate_document
from hearth.models import EngineHealth, PageRead, SearchResponse, SearchResult
from hearth.passage_history import History
from hearth.read_timing import HOST_QUEUE, READER_QUEUE
from hearth.search.topic import OFF_TOPIC
from hearth.snippet_parts import DATES, PASSAGE, PASSAGE_CHARS, split
from hearth.temporal import RequestPeriod, listing_dates, requested_period


def _health(engine: EngineHealth) -> str:
    if engine.reason == OFF_TOPIC:
        # It answered, with pages about something else (search/topic.py).
        return f": {OFF_TOPIC}"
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
    return lines


def _listing(index: int, result: SearchResult, request: RequestPeriod | None) -> str:
    details: list[str] = []
    period, dated = listing_dates(result)
    if dated:
        details.append(dated.label)
    elif result.published:
        details.append(f"Date: {_line(result.published)}")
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


def _degraded_warning(engines: Sequence[EngineHealth]) -> str:
    """State why the search is degraded in the same terms the engine health line uses."""
    unresponsive = sum(1 for e in engines if not e.ok and e.reason != OFF_TOPIC)
    off_topic = sum(1 for e in engines if not e.ok and e.reason == OFF_TOPIC)
    total = len(engines)
    if not off_topic:
        return "WARNING: search is degraded; at least half the requested engines failed."
    if not unresponsive:
        if off_topic == total:
            return f"WARNING: search is degraded; every requested engine was {OFF_TOPIC}."
        verb = "was" if off_topic == 1 else "were"
        return f"WARNING: search is degraded; {off_topic} of {total} engines {verb} {OFF_TOPIC}."
    u_verb = "was" if unresponsive == 1 else "were"
    o_verb = "was" if off_topic == 1 else "were"
    return (
        f"WARNING: search is degraded; {unresponsive} of {total} engines {u_verb} unresponsive "
        f"and {off_topic} {o_verb} {OFF_TOPIC}."
    )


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


def _header(response: SearchResponse, bounded: bool) -> str:
    lines: list[str] = []
    if response.degraded:
        lines.append(_degraded_warning(response.engines))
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
            ("WARNING: search is degraded.\n" if response.degraded else "")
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
                lines.extend((listing[: max(0, room - len(marker) - 2)], marker))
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
    header = _header(response, budget is not None)
    opening, closing = _delimiters("search results")
    health = "; ".join(_line(e.name) + _health(e) for e in response.engines)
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
    seen: History = {}
    return "\n\n".join(
        _render(r, max_chars_each, seen, 59_000 // len(responses)) for r in responses
    )
