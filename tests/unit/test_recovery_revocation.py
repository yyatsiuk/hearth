"""Default recovery permissions are checked after real config changes."""

import asyncio
from datetime import UTC, datetime

import pytest

from hearth.config import Settings, paths
from hearth.engine.challenge import controller
from hearth.engine.result import ScrapeResult
from hearth.models import BlockInfo, Document, ScrapeOptions
from hearth.policy.gate import PolicyGate
from tests.support.public_ladder import ScriptedPublicEngine
from tests.unit.test_fallback_policy import public_dns

URL = "https://example-forum.com/article"


class WaitingCapacity(asyncio.Semaphore):
    def __init__(self):
        super().__init__(0)
        self.waiting = asyncio.Event()

    async def acquire(self):
        self.waiting.set()
        return await super().acquire()


class BlockedReader(ScriptedPublicEngine):
    reads = 0

    async def read_public(self, url, options, deadline, retry_on_block):
        self.reads += 1
        return ScrapeResult(
            Document(
                url=url,
                final_url=url,
                status="blocked",
                fetched_at=datetime.now(UTC),
                block=BlockInfo(kind="cloudflare_challenge", evidence="fixture", suggestion="Wait"),
            )
        )


@pytest.mark.parametrize(
    "before",
    # From the shipped default, writing `enabled = false` leaves the policy fingerprint as
    # it was (config._LEGACY_DEFAULTS), so only the reload of config.toml turns it off.
    ["", "[browser_recovery]\nenabled = true\n"],
    ids=["default", "enabled-true"],
)
@pytest.mark.parametrize("override, expected_calls", [(None, 0), (True, 1)])
async def test_disabling_default_while_waiting_for_capacity(
    monkeypatch, before, override, expected_calls
):
    monkeypatch.delenv("HEARTH_BROWSER_RECOVERY__ENABLED", raising=False)
    config = paths().home / "config.toml"
    config.write_text(before, encoding="utf-8")
    settings = Settings()
    assert settings.browser_recovery.enabled
    slots = WaitingCapacity()
    calls = []

    async def read(url, *, budget_s, settings, gate, options):
        calls.append(settings.browser_recovery.enabled)
        return controller.RecoveryRead(
            Document(
                url=url,
                final_url=url,
                status="ok",
                tier="browser_recovery",
                markdown=("This fixture has enough readable text to represent an article. " * 6),
                fetched_at=datetime.now(UTC),
            )
        )

    monkeypatch.setattr(controller, "read_with_artifact", read)
    async with BlockedReader(settings, gate=PolicyGate(settings, resolver=public_dns)) as engine:
        engine._recovery.slots = slots
        task = asyncio.create_task(
            engine.scrape(URL, ScrapeOptions(fresh=True, browser_recovery=override))
        )
        try:
            await asyncio.wait_for(slots.waiting.wait(), 10)
            config.write_text("[browser_recovery]\nenabled = false\n", encoding="utf-8")
            slots.release()
            result = await asyncio.wait_for(task, 2)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert len(calls) == expected_calls
    assert result.ok == bool(expected_calls)
    assert slots._value == 1


async def test_default_revocation_during_cache_lookup(monkeypatch):
    config = paths().home / "config.toml"
    config.write_text("[browser_recovery]\nenabled = true\n", encoding="utf-8")
    settings = Settings()
    async with BlockedReader(settings, gate=PolicyGate(settings, resolver=public_dns)) as engine:

        async def cached(url, options):
            assert options.browser_recovery is True
            config.write_text("[browser_recovery]\nenabled = false\n", encoding="utf-8")
            return Document(
                url=url,
                final_url=url,
                status="ok",
                tier="browser_recovery",
                cached=True,
                markdown="Cached article",
                fetched_at=datetime.now(UTC),
            )

        async def unexpected(*args, **kwargs):
            pytest.fail("A disabled default must not reuse or launch recovery")

        monkeypatch.setattr(engine.cache, "get", cached)
        monkeypatch.setattr(controller, "read_with_artifact", unexpected)
        result = await engine.scrape(URL)
    assert not result.cached and result.status == "blocked"
    assert engine.reads == 1
