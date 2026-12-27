"""Bound batch search responses before they cross the daemon transport."""

import json

from hearth.config import KEENABLE_ENGINE
from hearth.models import BlockInfo, Document, EngineHealth, SearchResponse, SearchResult
from hearth.output.render import _slice
from hearth.search.listing_filters import window_notes
from hearth.search.parsing import phrase_warning
from hearth.search.previews import LONG_CHARS
from hearth.search.snippet_parts import PASSAGE_CHARS, WINDOW, SnippetParts, joined, split
from hearth.tools.caller import words

QUERY_BUDGET_BYTES = 1_000_000
DOCUMENT_EXCERPT_CHARS = 6000


def _excerpt(doc: Document) -> Document:
    block = doc.block
    if block:
        block = BlockInfo(
            kind=block.kind[:100], evidence=block.evidence[:500], suggestion=block.suggestion[:500]
        )
    markdown, end = _slice(doc.markdown, DOCUMENT_EXCERPT_CHARS, 0)
    warning = "Document metadata omitted for batch output."
    if end < len(doc.markdown):
        warning = f"Document truncated at character {end}; " + words(
            f"scrape its URL with offset={end}.", f"run hearth scrape URL --offset {end}."
        )
    return Document(
        url=doc.url,
        final_url=doc.final_url,
        status=doc.status,
        http_status=doc.http_status,
        title=doc.title[:500] if doc.title else None,
        markdown=markdown,
        content_type=doc.content_type,
        tier=doc.tier,
        block=block,
        error=doc.error[:500] if doc.error else None,
        stats=doc.stats,
        meta={key: doc.meta[key] for key in ("provider", "credits_used") if key in doc.meta},
        fetched_at=doc.fetched_at,
        cached=doc.cached,
        diagnostics=doc.diagnostics.model_copy(
            update={
                "egress": doc.diagnostics.egress[:100],
                "egress_routes": tuple(route[:100] for route in doc.diagnostics.egress_routes[:10]),
                "warnings": (
                    *(w[:300] for w in doc.diagnostics.warnings[:10]),
                    warning,
                ),
            }
        ),
    )


def _snippet(snippet: str, quote_chars: int) -> str:
    """Each part of a deep search's snippet keeps its own bound (snippet_parts.py)."""
    parts = split(snippet)
    return joined(
        SnippetParts(
            parts.quote[:quote_chars],
            parts.passage[:PASSAGE_CHARS],
            parts.dates[:300],
            parts.window,
        )
    )


def _short_snippet(snippet: str) -> str:
    parts = split(snippet)
    if parts.window:
        prefix = snippet.removesuffix(WINDOW + parts.window).removesuffix("\n")
        return joined(SnippetParts(prefix[:200], window=parts.window))
    return snippet[:200]


def _health(response: SearchResponse) -> tuple[EngineHealth, ...]:
    return tuple(
        EngineHealth(name=e.name[:100], ok=e.ok, reason=e.reason[:300] if e.reason else None)
        for e in response.engines[:100]
    )


def _fits(response: SearchResponse, engine_ranks: bool) -> bool:
    payload = (
        json.dumps(response.with_engine_ranks(), ensure_ascii=False, separators=(",", ":"))
        if engine_ranks
        else response.model_dump_json()
    )
    return len(payload.encode("utf-8")) <= QUERY_BUDGET_BYTES


def _short_listings(response: SearchResponse) -> tuple[SearchResult, ...]:
    return tuple(
        SearchResult(
            title=r.title[:500],
            url=r.url,
            snippet=_snippet(r.snippet, LONG_CHARS if KEENABLE_ENGINE in r.engines else 1000),
            published=r.published[:100] if r.published else None,
            engines=tuple(engine[:100] for engine in r.engines[:20]),
            engine_ranks={
                e[:100]: r.engine_ranks[e] for e in r.engines[:20] if e in r.engine_ranks
            },
            score=r.score,
            document=(
                _excerpt(r.document)
                if r.document and len(r.document.url) <= 8192 and len(r.document.final_url) <= 8192
                else None
            ),
        )
        for r in response.results[:50]
        if len(r.url) <= 8192
    )


def _budget_notes(response: SearchResponse, shown: tuple[SearchResult, ...]) -> tuple[str, ...]:
    notes = response.warnings
    if response.window_check is not None and len(shown) != len(response.results):
        window, day, dropped, _ = response.window_check
        old = window_notes(response.results, dropped, window, today=day, query=response.query)
        fresh = window_notes(shown, dropped, window, today=day, query=response.query)
        notes = tuple(line for w in notes for line in (fresh if w in old else (w,)))
    # Shortening a title or snippet can remove the last complete phrase match.
    previous = phrase_warning(response.query, response.results)
    if previous:
        notes = tuple(w for w in notes if w != previous)
    note = phrase_warning(response.query, shown)
    return (
        *(w[:300] for w in notes[:10]),
        *((note,) if note else ()),
        "Search results and documents truncated or omitted to fit the batch response budget.",
    )


def bound_batch_response(response: SearchResponse, *, engine_ranks: bool = False) -> SearchResponse:
    """Limit each query to 1 MB of UTF-8 JSON, retaining useful content when possible."""
    if _fits(response, engine_ranks):
        return response
    results = _short_listings(response)
    limited = SearchResponse(
        query=response.query[:4096],
        results=results,
        engines=_health(response),
        warnings=_budget_notes(response, results),
        cached=response.cached,
        requested_results=response.requested_results,
        disabled_engines=response.disabled_engines,
    )
    if _fits(limited, engine_ranks):
        return limited
    # Pathological escaped text can still exceed the cap; retain summaries and health.
    summaries = tuple(
        SearchResult(
            title=r.title[:100],
            url=r.url,
            snippet=_short_snippet(r.snippet),
            engines=r.engines,
            engine_ranks=r.engine_ranks,
        )
        for r in results[:10]
    )
    return SearchResponse(
        query=response.query[:4096],
        results=summaries,
        engines=_health(response)[:20],
        warnings=_budget_notes(response, summaries),
        cached=response.cached,
        requested_results=response.requested_results,
        disabled_engines=response.disabled_engines,
    )
