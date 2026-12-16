"""A car reply can leave before its reader closes. The daemon owns that reader."""

import asyncio
import logging
from unittest.mock import Mock

import pytest
from tests.support.fake_engine import FakeEngine
from tests.support.platform import ABSOLUTE_CWD

from hearth.config import Settings
from hearth.daemon import app as daemon
from hearth.daemon import offer_cars
from hearth.daemon.offer_car_plan import Part
from hearth.daemon.scrape_call import Reads
from hearth.daemon.tool_support import ToolCall, current
from hearth.offers.cars.contracts import CarArgumentError, Provider, Report
from hearth.tools.reply import ReplyCall


async def _timed_out_offer(
    monkeypatch: pytest.MonkeyPatch, service: daemon.Service, release: asyncio.Event
) -> asyncio.Event:
    cleaning = asyncio.Event()
    finished = asyncio.Event()

    async def read(part: Part, reader: offer_cars.Reader, families: tuple[Provider, ...]) -> Report:
        try:
            await asyncio.Future[None]()
        finally:
            cleaning.set()
            await release.wait()
            finished.set()
            raise CarArgumentError("private provider detail")

    monkeypatch.setattr(offer_cars, "read_part", read)
    monkeypatch.setattr(offer_cars, "_CALL_DEADLINE_S", 0)
    args = {"kind": "car_model", "topic": "value", "make": "Example", "model": "One"}
    body = ReplyCall(cwd=ABSOLUTE_CWD, arguments=args)
    token = current.set(ToolCall(body, Mock(), Reads(service, logging.getLogger(__name__))))
    try:
        reply = await offer_cars.car_offers(body)
        assert "did not finish before the call deadline" in reply.text and cleaning.is_set()
    finally:
        current.reset(token)
    return finished


async def test_shutdown_joins_timed_out_offers_before_closing_readers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(daemon, "create_engine", lambda *args, **kwargs: FakeEngine())
    service = daemon.Service(Settings())
    release = asyncio.Event()
    finished = await _timed_out_offer(monkeypatch, service, release)
    observed: list[bool] = []

    async def close_engine() -> None:
        observed.append(finished.is_set())

    monkeypatch.setattr(service.engine, "close", close_engine)
    closing = asyncio.create_task(service.close())
    try:
        # An offer which is still cleaning up must hold the engine open.
        await asyncio.wait({closing}, timeout=0.15)
        assert not observed, "engine closed before offer teardown finished"
        release.set()
        await closing
        assert observed == [True], "engine closed before offer teardown finished"
    finally:
        release.set()
        await closing
        await asyncio.wait_for(finished.wait(), 10)


async def test_abandoned_offer_teardown_failure_is_logged(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(daemon, "create_engine", lambda *args, **kwargs: FakeEngine())
    service = daemon.Service(Settings())
    release = asyncio.Event()
    finished = await _timed_out_offer(monkeypatch, service, release)
    try:
        release.set()
        await asyncio.wait_for(finished.wait(), 10)
        await asyncio.sleep(0)
        assert any(
            "Guide value" in r.getMessage() and "CarArgumentError" in r.getMessage()
            for r in caplog.records
        ), "late failure was discarded"
        assert "private provider detail" not in caplog.text
    finally:
        await service.close()


async def test_shutdown_proceeds_after_one_shared_read_timeout(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(daemon, "create_engine", lambda *args, **kwargs: FakeEngine())
    monkeypatch.setattr(daemon, "_READ_SHUTDOWN_S", 0.025, raising=False)
    service = daemon.Service(Settings())
    release = asyncio.Event()
    finished = await _timed_out_offer(monkeypatch, service, release)
    # The ordinary batch is cancelled. Neither timed-out offer accepts a second cancellation.
    batch = asyncio.create_task(asyncio.sleep(60))
    service.batch_tasks.add(batch)
    try:
        await asyncio.wait_for(service.close(), timeout=1)
        assert batch.cancelled() and not finished.is_set()
        assert "2 reads still closing at daemon shutdown" in caplog.text
    finally:
        release.set()
        await asyncio.wait_for(finished.wait(), timeout=10)
