"""Request-owned reads must stop when their caller is cancelled or a sibling fails."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from hearth.daemon import offer_depreciation
from hearth.offers.cars.contracts import CarQuery
from hearth.offers.cars.cost import service
from hearth.offers.cars.cost.economy import Selection
from hearth.offers.cars.cost.models import Assumptions, Vehicle

_QUERY = CarQuery(kind="value", topic="ownership_cost", make="Example", model="One")
_VEHICLE = Vehicle(year=2024, make="Example", model="One")


@pytest.mark.parametrize("failure", ["caller_cancel", "market_error"])
async def test_ownership_stops_other_reads(monkeypatch, failure) -> None:
    started = asyncio.Event()
    readers = []
    market_readers = []

    async def block(*args, **kwargs):
        readers.append(asyncio.current_task())
        if len(readers) == 2:
            started.set()
        await asyncio.Future()

    async def listings(*args, **kwargs):
        market_readers.append(asyncio.current_task())
        if failure == "market_error":
            await started.wait()
            raise ValueError("listings failed")
        await asyncio.Future()

    monkeypatch.setattr(
        service, "resolve_cost_vehicle", AsyncMock(return_value=Selection(_VEHICLE))
    )
    monkeypatch.setattr(service, "guide_costs", block)
    monkeypatch.setattr(service, "_energy", block)
    monkeypatch.setattr(service, "market_curve", listings)
    loop = asyncio.get_running_loop()
    budget = 2 if failure == "caller_cancel" else 0.05
    call = asyncio.create_task(
        service._case(_QUERY, AsyncMock(), Assumptions(), (), 2026, None, loop.time() + budget)
    )
    try:
        await asyncio.wait_for(started.wait(), timeout=10)
        if failure == "caller_cancel":
            call.cancel()
            with pytest.raises(asyncio.CancelledError):
                await call
        else:
            with pytest.raises(ValueError, match="listings failed"):
                await call
        assert all(reader.cancelled() for reader in readers), "sibling reads still pending"
        assert market_readers[0].done(), "market read still pending"
    finally:
        for reader in readers + market_readers:
            reader.cancel()
        await asyncio.gather(*readers, *market_readers, return_exceptions=True)


async def test_depreciation_stops_market_read_on_cancellation(monkeypatch) -> None:
    entered = asyncio.Event()
    stopped = asyncio.Event()
    release = asyncio.Event()

    async def listings(*args, **kwargs):
        entered.set()
        try:
            await release.wait()
        finally:
            stopped.set()

    monkeypatch.setattr(offer_depreciation, "market_curve", listings)
    call = asyncio.create_task(offer_depreciation._market(_QUERY, None, (), newest=2024, horizon=5))
    try:
        await asyncio.wait_for(entered.wait(), timeout=10)
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        assert stopped.is_set(), "market read survived cancellation"
    finally:
        release.set()
        await asyncio.wait_for(stopped.wait(), timeout=10)
