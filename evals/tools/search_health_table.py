"""Print synthetic search statuses and the literal CLI and MCP lines for one revision.

Use the revision's src directory on PYTHONPATH. See evals/search/health-r1.md for the
three-revision command. No HTTP requests are permitted, including to the local daemon.
"""

import argparse
import asyncio
import csv
import logging
import sys
from collections.abc import Callable, Iterator
from itertools import product
from types import SimpleNamespace

import httpx
from starlette.requests import Request

from hearth.config import SearchSettings
from hearth.daemon.scrape_call import Reads
from hearth.models import SearchOptions
from hearth.search.backend import SearxngBackend, late_outcome
from hearth.search.client import SearxngClient
from hearth.search.forms import EngineOutcome, EngineTime
from hearth.search.fusion import EngineList
from hearth.search.output import render_search
from hearth.search.parsing import RawResult, SearchPayload, SiteFilter
from hearth.tools.caller import replying
from hearth.tools.requests import SearchRequest

ENGINES = ("duckduckgo web", "yandex", "yahoo", "naver")
STATES = ("ok", "failed", "timeout", "slow", "suspended", "off-topic", "empty")


def cases() -> Iterator[tuple[str, str, tuple[str, ...], int, int]]:
    yield "a", "battery", ("ok",) * 4, 2, 3
    yield "b", "battery", ("ok", "empty", "empty", "empty"), 10, 10
    yield "c", "battery", ("ok", "timeout", "empty", "empty"), 10, 10
    yield "d", "battery", ("ok", "ok", "ok", "slow"), 7, 10
    yield "e", "电池容量", ("empty", "ok", "off-topic", "slow"), 10, 10
    for pattern in product(STATES, repeat=len(ENGINES)):
        # An ordinary four-engine cutoff requires three nonempty answers. Case e above
        # injects the requested outcome after scheduling, even though only two answered with rows.
        if "slow" in pattern and sum(s in ("ok", "off-topic") for s in pattern) < 3:
            continue
        if "off-topic" in pattern and "ok" not in pattern:
            continue  # The filter needs a contrasting on-topic list.
        for query, limit in product(("battery", "аккумулятор", "배터리"), (2, 3)):
            yield "matrix", query, pattern, 2, limit


def outcome(name: str, state: str, query: str, count: int) -> EngineOutcome:
    if state == "slow":
        return late_outcome(name, 1.35)
    if state == "failed":
        return EngineOutcome(name, reason="ConnectError", connection_failed=True)
    if state in ("timeout", "suspended"):
        return EngineOutcome(name, SearchPayload(unresponsive_engines=((name, state),)))
    if state == "empty":
        return EngineOutcome(name, SearchPayload())
    term = "beaches" if state == "off-topic" else query
    results = tuple(
        RawResult(title=f"{term} {n}", url=f"https://fixture.example/{term}/{n}")
        for n in range(1, count + 1)
    )
    return EngineOutcome(name, SearchPayload(results=results))


class Fixture(SearxngBackend):
    outcomes: tuple[EngineOutcome, ...]

    async def ask(
        self,
        query: str,
        options: SearchOptions,
        engines: tuple[str, ...],
        disabled: tuple[str, ...],
        on_answer: Callable[[tuple[EngineList, ...]], None] | None = None,
        *,
        deadline: float | None = None,
        engine_time: EngineTime | None = None,
        unfiltered: frozenset[str] = frozenset(),
        site_scoped: bool = False,
        site: SiteFilter | None = None,
    ) -> tuple[EngineOutcome, ...]:
        assert engines == ENGINES
        return self.outcomes


def no_http(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"Unexpected HTTP request to {request.url.host}")


async def snapshot(revision: str, header: bool) -> None:
    writer = csv.writer(sys.stdout)
    if header:
        writer.writerow(
            (
                "revision",
                "case",
                *ENGINES,
                "query",
                "requested",
                "returned",
                "status",
                "CLI first",
                "CLI health",
                "MCP first",
                "MCP health",
            )
        )
    backend = Fixture(SearchSettings(), transport=httpx.MockTransport(no_http))
    client = SearxngClient(backend=backend, model=lambda: None)
    # A stand-in for Service: Reads.search reads only `service.search`, and building a real
    # Service starts an engine. Checked as `Reads(Service, ...)`, so it needs this ignore.
    stand_in = SimpleNamespace(search=client)
    reads = Reads(stand_in, logging.getLogger(__name__))  # type: ignore[arg-type]
    try:
        for name, query, states, count, limit in cases():
            backend.outcomes = tuple(
                outcome(e, s, query, count) for e, s in zip(ENGINES, states, strict=True)
            )
            options = SearchOptions(engines=",".join(ENGINES), max_results=limit)
            request = Request({"type": "http"})
            response = await reads.search(
                SearchRequest(cwd="/", query=query, options=options), request
            )
            row = [
                revision,
                name,
                *states,
                query,
                limit,
                len(response.results),
                request.state.log_fields["status"],
            ]
            for caller in ("cli", "mcp"):
                with replying(caller, "search"):
                    lines = render_search(response).splitlines()
                row.extend((lines[0], lines[-1]))
            writer.writerow(row)
    finally:
        await client.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("revision", help="Label for these rows in the combined CSV")
    parser.add_argument("--no-header", action="store_true", help="Append rows to an existing table")
    args = parser.parse_args()
    logging.disable(logging.WARNING)
    asyncio.run(snapshot(args.revision, not args.no_header))
