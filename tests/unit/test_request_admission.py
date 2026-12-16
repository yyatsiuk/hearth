"""Actual request hops share admission; queued bulk work keeps its active budget."""

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
from playwright.async_api import BrowserContext, Page

from hearth.config import BrowserSettings, HostPolicy, PolicySettings, Settings
from hearth.engine import Engine
from hearth.engine.browser.driver import ChromeManager
from hearth.engine.browser.fetch import BrowserFetch
from hearth.engine.direct.client import DirectClient
from hearth.models import ScrapeOptions
from hearth.policy.gate import PolicyGate
from hearth.reading.request_budget import RequestBudget
from hearth.request_context import request_scope
from tests.support.engine_defaults import NullCache
from tests.support.platform import SLOW_MACHINE


def settings(*rules: HostPolicy) -> Settings:
    return Settings(
        policy_defaults=PolicySettings(
            allow_private_hosts=True, default_min_interval_s=0, default_jitter_s=0
        ),
        policy=rules,
    )


@asynccontextmanager
async def engine_for(gate: PolicyGate, handler: httpx.MockTransport) -> AsyncIterator[Engine]:
    async with Engine(
        gate.settings, gate=gate, cache=NullCache(), direct=DirectClient(gate, transport=handler)
    ) as engine:
        yield engine


async def test_redirect_aliases_share_destination_capacity_and_pacing() -> None:
    gate = PolicyGate(
        settings(
            HostPolicy(host="shared.example-forum.com", max_concurrency=1, min_interval_s=0.08)
        )
    )
    active = peak = 0
    starts: list[float] = []

    async def respond(request: httpx.Request) -> httpx.Response:
        nonlocal active, peak
        if request.url.host != "shared.example-forum.com":
            return httpx.Response(
                302, headers={"location": "https://shared.example-forum.com/final.txt"}
            )
        active += 1
        peak = max(peak, active)
        starts.append(time.monotonic())
        await asyncio.sleep(0.04)
        active -= 1
        return httpx.Response(200, text="final content")

    async with engine_for(gate, httpx.MockTransport(respond)) as engine:
        docs = await asyncio.gather(
            *(
                engine.scrape(f"https://{alias}.example-forum.com/start.txt")
                for alias in ("one", "two")
            )
        )
    assert [doc.status for doc in docs] == ["ok", "ok"]
    assert peak == 1
    assert starts[1] - starts[0] >= 0.075


async def test_same_host_redirect_reenters_pacing_after_closing_response() -> None:
    clock = [0.0]
    starts: list[float] = []
    closed: list[str] = []

    async def sleep(seconds: float) -> None:
        assert closed == ["redirect"]
        clock[0] += seconds

    class Body(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield b""

        async def aclose(self) -> None:
            closed.append("redirect")

    def respond(request: httpx.Request) -> httpx.Response:
        starts.append(clock[0])
        if request.url.path == "/start.txt":
            return httpx.Response(302, headers={"location": "/final.txt"}, stream=Body())
        return httpx.Response(200, text="final content")

    gate = PolicyGate(
        settings(HostPolicy(host="example-forum.com", max_concurrency=1, min_interval_s=3)),
        clock=lambda: clock[0],
        sleep=sleep,
    )
    async with engine_for(gate, httpx.MockTransport(respond)) as engine:
        doc = await engine.scrape("https://example-forum.com/start.txt")
    assert doc.status == "ok", doc.error
    assert starts == [0, 3]


async def test_opposite_redirects_do_not_hold_the_original_host_slot() -> None:
    gate = PolicyGate(settings(HostPolicy(host="example-forum.com", max_concurrency=1)))
    entered = 0
    ready = asyncio.Event()

    async def respond(request: httpx.Request) -> httpx.Response:
        nonlocal entered
        if request.url.path == "/start.txt":
            entered += 1
            if entered == 2:
                ready.set()
            await ready.wait()
            host = "b" if request.url.host.startswith("a.") else "a"
            return httpx.Response(
                302, headers={"location": f"https://{host}.example-forum.com/final.txt"}
            )
        return httpx.Response(200, text="final content")

    async with engine_for(gate, httpx.MockTransport(respond)) as engine:
        async with asyncio.timeout(1):
            docs = await asyncio.gather(
                *(
                    engine.scrape(f"https://{host}.example-forum.com/start.txt")
                    for host in ("a", "b")
                )
            )
    assert [doc.status for doc in docs] == ["ok", "ok"]


async def test_cancelled_request_releases_capacity_for_next_request() -> None:
    gate = PolicyGate(settings(HostPolicy(host="example-forum.com", max_concurrency=1)))
    entered = asyncio.Event()
    starts: list[str] = []

    async def respond(request: httpx.Request) -> httpx.Response:
        starts.append(request.url.path)
        if request.url.path == "/first.txt":
            entered.set()
            await asyncio.Event().wait()
        return httpx.Response(200, text="second content")

    async with DirectClient(gate, transport=httpx.MockTransport(respond)) as direct:
        first = asyncio.create_task(direct.fetch("https://example-forum.com/first.txt", timeout=1))
        await entered.wait()
        second = asyncio.create_task(
            direct.fetch("https://example-forum.com/second.txt", timeout=1)
        )
        await asyncio.sleep(0.02)
        assert starts == ["/first.txt"]
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        async with asyncio.timeout(1):
            assert (await second).status == 200
    assert gate._active["example-forum.com"] == 0


@pytest.mark.slow
@pytest.mark.parametrize("adapter", [False, True])
async def test_bulk_redirect_and_api_queues_do_not_spend_active_timeout(adapter: bool) -> None:
    endpoint = "https://shared.example-forum.com/final.txt"
    gate = PolicyGate(settings(HostPolicy(host="shared.example-forum.com", max_concurrency=1)))
    attempts: list[str] = []
    limit = 0.1 * SLOW_MACHINE

    def respond(request: httpx.Request) -> httpx.Response:
        attempts.append(request.url.host)
        if request.url.host == "shared.example-forum.com":
            if adapter:
                return httpx.Response(200, json={"name": "fixture", "readme": "# Fixture\nText"})
            return httpx.Response(200, text="final content")
        return httpx.Response(302, headers={"location": endpoint})

    async with engine_for(gate, httpx.MockTransport(respond)) as engine:
        async with gate.slot(endpoint):
            with request_scope("batch"):
                url = (
                    "https://npmjs.com/package/fixture"
                    if adapter
                    else "https://one.example-forum.com/start.txt"
                )
                task = asyncio.create_task(engine.scrape(url, ScrapeOptions(timeout_s=limit)))
            await asyncio.sleep(2 * limit)
            assert "shared.example-forum.com" not in attempts
        doc = await task
    assert doc.status == "ok", doc.error
    assert max(gate._throttle._states["shared.example-forum.com"].samples) < limit


async def test_bulk_active_network_time_still_expires() -> None:
    gate = PolicyGate(settings())

    async def respond(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.2)
        return httpx.Response(200, text="late content")

    async with engine_for(gate, httpx.MockTransport(respond)) as engine:
        with request_scope("batch"):
            doc = await engine.scrape(
                "https://example-forum.com/a.txt", ScrapeOptions(timeout_s=0.05)
            )
    assert doc.status == "error"
    assert doc.block and doc.block.kind == "timeout"


async def test_browser_callback_uses_actual_host_lease_until_context_closes() -> None:
    gate = PolicyGate(settings(HostPolicy(host="example-forum.com", max_concurrency=1)))
    continued: list[str] = []

    class Session:
        async def send(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
            if method == "Fetch.continueRequest":
                continued.append(params["requestId"])
            return {}

    async def close() -> None:
        assert gate._active["example-forum.com"] == 1

    page = cast(Page, SimpleNamespace(context=SimpleNamespace(close=close)))
    readers = [BrowserFetch(page, gate, "https://example-forum.com/") for _ in range(2)]
    for reader in readers:
        reader._main_frame = "main"

    def paused(identifier: str) -> dict[str, Any]:
        return {
            "requestId": identifier,
            "request": {"url": "https://example-forum.com/"},
            "resourceType": "Document",
            "frameId": "main",
        }

    await readers[0]._handle(paused("one"), Session())
    second = asyncio.create_task(readers[1]._handle(paused("two"), Session()))
    await asyncio.sleep(0.02)
    assert continued == ["one"]
    await readers[0].__aexit__()
    async with asyncio.timeout(1):
        await second
    await readers[1].__aexit__()
    assert continued == ["one", "two"]
    assert gate._active["example-forum.com"] == 0


async def test_browser_callback_preserves_job_scope_and_redirect_spacing() -> None:
    clock = [0.0]
    starts: list[float] = []

    async def sleep(seconds: float) -> None:
        clock[0] += seconds

    class Session:
        async def send(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
            starts.append(clock[0])
            return {}

    gate = PolicyGate(
        Settings(policy_defaults=PolicySettings(allow_private_hosts=True)),
        clock=lambda: clock[0],
        sleep=sleep,
        random=lambda: 0,
    )
    with request_scope("crawl"):
        reader = BrowserFetch(cast(Page, None), gate, "https://example-forum.com/")
    reader._main_frame = "main"
    for identifier in ("initial", "redirect"):
        await reader._handle(
            {
                "requestId": identifier,
                "request": {"url": "https://example-forum.com/"},
                "resourceType": "Document",
                "frameId": "main",
            },
            Session(),
        )
    assert starts == [0, 0.5]
    await reader._release_main()


async def test_redirect_destination_feedback_sets_cooldown_without_backing_off_aliases() -> None:
    clock = [0.0]
    starts: list[float] = []

    async def sleep(seconds: float) -> None:
        clock[0] += seconds

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.host != "shared.example-forum.com":
            return httpx.Response(
                302, headers={"location": "https://shared.example-forum.com/final.txt"}
            )
        starts.append(clock[0])
        return httpx.Response(429, headers={"retry-after": "12"})

    gate = PolicyGate(settings(), clock=lambda: clock[0], sleep=sleep)
    async with engine_for(gate, httpx.MockTransport(respond)) as engine:
        with request_scope("batch"):
            for host in ("one", "two"):
                doc = await engine.scrape(f"https://{host}.example-forum.com/start.txt")
                assert doc.http_status == 429
    assert starts == [0, 12]
    assert gate._throttle.limits("shared.example-forum.com") == (1, 2)
    assert gate._throttle.limits("one.example-forum.com") == (2, 0.5)


async def test_ordinary_scrape_timeout_includes_admission_wait() -> None:
    gate = PolicyGate(settings(HostPolicy(host="example-forum.com", max_concurrency=1)))
    attempts: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        attempts.append(request.url.path)
        return httpx.Response(200, text="not reached")

    async with (
        engine_for(gate, httpx.MockTransport(respond)) as engine,
        gate.slot("https://example-forum.com/held.txt"),
    ):
        result = await engine.scrape(
            "https://example-forum.com/queued.txt", ScrapeOptions(timeout_s=0.03)
        )
    assert result.block and result.block.kind == "timeout"
    assert attempts == []


async def test_bulk_browser_capacity_queue_preserves_active_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = ChromeManager(BrowserSettings(max_tabs=1))

    async def new_page() -> Page:
        return cast(Page, object())

    async def close() -> None:
        return None

    async def context() -> BrowserContext:
        return cast(BrowserContext, SimpleNamespace(new_page=new_page, close=close))

    monkeypatch.setattr(manager, "_context", context)

    async def acquire() -> bool:
        async with RequestBudget(0.04, exclude_queue=True), manager.page():
            return True

    try:
        async with manager._slots:
            pending = asyncio.create_task(acquire())
            await asyncio.sleep(0.08)
            assert not pending.done()
        assert await pending
        assert manager._active == 0
        assert manager._slots._value == 1
    finally:
        await manager.close()
