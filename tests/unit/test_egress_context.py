"""Concurrent jobs retain independent route provenance and cache partitions."""

import asyncio
from datetime import UTC, datetime

from hearth.cache.store import document_key
from hearth.egress.context import record_route, route_scope
from hearth.models import Document, ScrapeOptions


async def test_routes_and_cache_partitions_do_not_leak_across_concurrent_jobs() -> None:
    url = "https://example-forum.com/article"
    original = Document(url=url, final_url=url, status="ok", fetched_at=datetime.now(UTC))
    ordinary = document_key(url, ScrapeOptions())

    async def run(name: str, second: str) -> tuple[str, Document]:
        with route_scope(name, name) as trace:
            record_route(second)
            await asyncio.sleep(0)
            return document_key(url, ScrapeOptions()), trace.stamp(original)

    first, second = await asyncio.gather(run("nord", "direct"), run("office", "office"))
    assert len({ordinary, first[0], second[0]}) == 3
    assert first[1].diagnostics.egress_routes == ("nord", "direct")
    assert second[1].diagnostics.egress_routes == ("office",)
    assert original.diagnostics.egress == "direct"
    assert document_key(url, ScrapeOptions()) == ordinary
