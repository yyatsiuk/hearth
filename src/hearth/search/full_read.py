"""Keep a result's date check and passage on the version of the page attached to it.

A deep search or a time window first glances at its candidates to place and date them.
`scrape_top` then reads the first results in full, and that read can be another version: an
edited page, a different redirect, a render with more text. A verdict, passage and date taken
from the glance would then describe a page the reader never sees. A successful attachment supplies
the text the reader sees, even when that text is incomplete. Recheck it and replace a result
that falls outside the window with the next candidate. One extra
round can fill vacated places, within the remaining time and with paid fallback off. Any
further replacement keeps just its checked glance.
"""

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass

from hearth.models import Document, SearchResult
from hearth.reading.focus import table_url
from hearth.search.deep import DeepReads, annotate, page_text
from hearth.search.snippet_parts import split
from hearth.temporal import search_dates

# Extra rounds of full reads for candidates that replace a result the first reads removed.
BACKFILLS = 1

type Question = str | Mapping[str, str]
# The candidates and what was read to date them, as the ordered candidates and the count the
# date check dropped.
type Present = Callable[[tuple[SearchResult, ...], DeepReads], tuple[tuple[SearchResult, ...], int]]
# Reads the first results that lack a full read; the rest of the tuple is returned unchanged.
type Attach = Callable[[tuple[SearchResult, ...], bool], Awaitable[tuple[SearchResult, ...]]]


@dataclass(frozen=True)
class Settled:
    results: tuple[SearchResult, ...]
    # What the final date check dropped, and how many candidates it left, shown or not.
    outside: int
    remaining: int


def supersedes(full: Document, reads: DeepReads, url: str) -> bool:
    """Whether a full read shows a page other than the glance that placed and dated `url`."""
    if not full.ok:
        return False
    glance = reads.documents.get(url)
    if glance is full:
        return False
    if glance is None or not glance.ok:
        return True
    # The date filter also consults the main view's revision when it is absent
    # from search_dates (a weak, read-day timestamp can veto a date claim).
    if any(
        glance.meta.get(k) != full.meta.get(k) for k in ("main_window_modified", "modified_time")
    ):
        return True
    return (glance.final_url, glance.markdown, search_dates(glance)) != (
        full.final_url,
        full.markdown,
        search_dates(full),
    )


async def settle(  # noqa: PLR0913 - one call per search path; each argument is its own input
    rows: tuple[SearchResult, ...],
    reads: DeepReads,
    *,
    present: Present,
    attach: Attach,
    deadline: float,
    limit: int | None,
    count: int,
    question: Question | None,
) -> Settled:
    """The results to show, each with a full read that agrees with the check beside it.

    `rows` are the candidates before their date check, annotated from the glance when the
    search is deep (`question` is then set). `present` orders them and applies the check.
    """
    attached: dict[str, Document] = {}
    for attempt in range(BACKFILLS + 1):
        ordered, outside = present(rows, reads)
        held = _holding(ordered, attached, limit)
        if attempt == 0:
            top = await attach(held, False)
        else:
            if asyncio.get_running_loop().time() >= deadline:
                break
            try:
                async with asyncio.timeout_at(deadline):
                    top = await attach(held, True)
            except TimeoutError:
                break
        attached |= {r.url: r.document for r in top if r.document is not None}
        newer = {
            r.url: r.document
            for r in top
            if r.document is not None and supersedes(r.document, reads, r.url)
        }
        if not newer:
            return Settled(top, outside, len(ordered))
        rows, reads = await _revised(rows, reads, newer, question)
    # Out of rounds. Every full read so far is in `reads`; what the check now puts in the
    # first results and has not been read keeps only its checked glance.
    ordered, outside = present(rows, reads)
    top = tuple(
        row.model_copy(update={"full_read_deferred": True})
        if i < count and row.document is None and not table_url(row.url)
        else row.model_copy(update={"document": None})
        if i >= count and row.document
        else row
        for i, row in enumerate(_holding(ordered, attached, limit))
    )
    return Settled(top, outside, len(ordered))


def _holding(
    ordered: tuple[SearchResult, ...], attached: Mapping[str, Document], limit: int | None
) -> tuple[SearchResult, ...]:
    """The results to show, with the full reads already made."""
    return tuple(
        row.model_copy(update={"document": attached[row.url]})
        if row.url in attached and row.document is None
        else row
        for row in (ordered if limit is None else ordered[:limit])
    )


async def _revised(
    rows: tuple[SearchResult, ...],
    reads: DeepReads,
    newer: Mapping[str, Document],
    question: Question | None,
) -> tuple[tuple[SearchResult, ...], DeepReads]:
    """The candidates and reads once `newer` full reads stand in for their glances."""
    reads = reads.superseded_by(newer)
    if question is None:
        return rows, reads
    pages = {url: text for url, doc in newer.items() if (text := page_text(doc)) is not None}
    # Start from the engine's own quote so the glance's passage and dates do not linger.
    bare = tuple(
        row.model_copy(
            update={"snippet": split(row.snippet).quote, "published": None, "page": None}
        )
        for row in rows
        if row.url in newer
    )
    again = {r.url: r for r in await asyncio.to_thread(annotate, bare, reads, pages, question)}
    return tuple(again.get(row.url, row) for row in rows), reads
