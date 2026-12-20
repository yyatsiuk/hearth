"""The caller can recover its finished read while storage of the public refusal is pending."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from hearth.engine import Engine
from hearth.engine.ladder.signed_in import BulkAfterCheck, SignedIn, signed_in_scope
from hearth.engine.result import ScrapeResult
from hearth.models import Document, ScrapeOptions
from hearth.reading.timing import ReadTiming, timing_scope
from hearth.request_context import request_scope
from tests.support.engine_defaults import SchemeGate
from tests.unit.engine.test_after_check_router import PAGE, blocked


async def test_cancellation_during_cache_write_retains_the_replacement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    public = blocked()
    private = Document(
        url=PAGE,
        final_url=PAGE,
        status="ok",
        tier="connected_browser",
        markdown="Only in the signed-in reading",
        fetched_at=public.fetched_at,
    )
    timing = ReadTiming()
    writing = asyncio.Event()

    def retain(document: Document) -> None:
        timing.retained_document = document

    async def owner(*args: object) -> SignedIn:
        assert timing.retained_document and timing.retained_document.block == public.block
        return SignedIn(document=private)

    async def put(
        url: str,
        options: ScrapeOptions,
        document: Document,
        *,
        source: bytes | None,
        storable: bool,
    ) -> None:
        writing.set()
        await asyncio.Future()

    timing.retain_refusal = retain
    async with Engine(gate=SchemeGate(), passes=None, unlock_available=False) as engine:
        monkeypatch.setattr(engine.public, "read", AsyncMock(return_value=ScrapeResult(public)))
        cache_write = AsyncMock(side_effect=put)
        monkeypatch.setattr(engine.cache, "put", cache_write)
        token = timing_scope.set(timing)
        try:
            with request_scope("batch"), signed_in_scope(BulkAfterCheck(owner)):
                read = asyncio.create_task(engine.scrape(PAGE))
                try:
                    await asyncio.wait_for(writing.wait(), 10)
                finally:
                    read.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await read
        finally:
            timing_scope.reset(token)

    held = timing.retained_document
    assert held and held.ok and held.tier == private.tier and held.markdown == private.markdown
    cache_write.assert_awaited_once()
    url, _, offered = cache_write.await_args.args
    assert url == PAGE
    # Only the request's route and elapsed time may differ from the public reading.
    stamped = {"diagnostics": {"egress", "egress_routes", "total_ms"}}
    assert offered.model_dump(exclude=stamped) == public.model_dump(exclude=stamped)
    assert cache_write.await_args.kwargs == {"source": None, "storable": True}
