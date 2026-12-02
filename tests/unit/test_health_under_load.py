"""Health answers while the browser is busy: clients give it one second (2026-11-18)."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from hearth.config import PolicySettings, Settings
from tests.support.fake_engine import FakeEngine
from tests.unit.test_batch_output_files import service_client


class BusyBrowserEngine(FakeEngine):
    """An engine whose browser lease is held, as during a Chrome launch on a loaded machine."""

    def __init__(self) -> None:
        super().__init__()
        self.released = asyncio.Event()
        self.leases = 0

    @asynccontextmanager
    async def operation(self) -> AsyncIterator[None]:
        self.leases += 1
        await self.released.wait()
        yield


async def test_health_does_not_wait_for_the_browser_lease(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = BusyBrowserEngine()
    settings = Settings(policy_defaults=PolicySettings(allow_private_hosts=True))
    async with service_client(monkeypatch, tmp_path, engine, settings) as client:
        try:
            response = await asyncio.wait_for(client.get("/v1/health"), timeout=1)
        finally:
            engine.released.set()
        assert response.status_code == 200
        assert response.json()["pid"]
        assert engine.leases == 0


async def test_reads_still_hold_the_browser_lease(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = BusyBrowserEngine()
    settings = Settings(policy_defaults=PolicySettings(allow_private_hosts=True))
    async with service_client(monkeypatch, tmp_path, engine, settings) as client:
        read = asyncio.create_task(
            client.post("/v1/scrape", json={"cwd": str(tmp_path), "url": "https://example.com/"})
        )
        await asyncio.sleep(0.05)
        assert engine.leases == 1 and not read.done()
        engine.released.set()
        assert (await read).status_code == 200
