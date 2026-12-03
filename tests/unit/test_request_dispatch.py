"""Admission must not let Chrome's dispatch delays compress outgoing request gaps."""

import asyncio
import time
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
from playwright.async_api import Error, Page

from hearth.config import HostPolicy
from hearth.engine.browser.fetch import BrowserFetch
from hearth.engine.direct.client import DirectClient
from hearth.policy.gate import PolicyGate
from hearth.reading.request_budget import network_slot
from tests.unit.test_request_admission import settings


async def test_browser_dispatch_delay_cannot_compress_same_host_start_gap() -> None:
    gate = PolicyGate(settings(HostPolicy(host="example-forum.com", min_interval_s=0.15)))
    sent: list[float] = []

    async def close() -> None:
        pass

    page = cast(Page, SimpleNamespace(context=SimpleNamespace(close=close)))
    readers = [BrowserFetch(page, gate, "https://example-forum.com/") for _ in range(2)]

    class Session:
        def __init__(self, index: int) -> None:
            self.index = index

        async def send(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
            if self.index == 0:
                await asyncio.sleep(0.1)  # Measured CDP/route delay after admission can vary.
            sent.append(time.monotonic())
            readers[self.index]._request_extra(
                {"requestId": str(self.index), "resourceIPAddressSpace": "Public"}
            )
            return {}

    async def start(index: int) -> None:
        readers[index]._main_frame = "main"
        readers[index]._main_requests.add(str(index))
        await readers[index]._handle(
            {
                "requestId": str(index),
                "networkId": str(index),
                "request": {"url": "https://example-forum.com/"},
                "resourceType": "Document",
                "frameId": "main",
            },
            Session(index),
        )

    try:
        await asyncio.gather(start(0), start(1))
        assert sent[1] - sent[0] >= 0.15
    finally:
        for reader in readers:
            await reader.__aexit__()


async def test_unacknowledged_dispatch_blocks_same_host_plain_slot_only() -> None:
    gate = PolicyGate(settings(HostPolicy(host="example-forum.com", max_concurrency=3)))
    entered = asyncio.Event()

    async def ordinary_slot() -> None:
        async with gate.slot("https://example-forum.com/second"):
            entered.set()

    async with network_slot(gate, "https://example-forum.com/first") as lease:
        pending = asyncio.create_task(ordinary_slot())
        async with gate.slot("https://unrelated.example/other"):
            await asyncio.sleep(0.02)
            assert not entered.is_set()
        await lease.acknowledge()
        async with asyncio.timeout(1):
            await pending
    assert gate._active["example-forum.com"] == 0


async def test_header_write_ack_allows_parallel_requests_before_first_response() -> None:
    gate = PolicyGate(settings(HostPolicy(host="example-forum.com", max_concurrency=2)))
    second_started = asyncio.Event()

    async def respond(request: httpx.Request) -> httpx.Response:
        await request.extensions["trace"]("http11.send_request_headers.complete", {})
        if request.url.path == "/first":
            await second_started.wait()
        else:
            second_started.set()
        return httpx.Response(200, text="content")

    async with DirectClient(gate, transport=httpx.MockTransport(respond)) as direct:
        async with asyncio.timeout(1):
            results = await asyncio.gather(
                direct.fetch("https://example-forum.com/first", timeout=1),
                direct.fetch("https://example-forum.com/second", timeout=1),
            )
    assert [raw.status for raw in results] == [200, 200]


def _reader(gate: PolicyGate) -> BrowserFetch:
    async def close() -> None:
        pass

    page = cast(Page, SimpleNamespace(context=SimpleNamespace(close=close)))
    reader = BrowserFetch(page, gate, "https://example-forum.com/")
    reader._main_frame = "main"
    return reader


async def _navigate(reader: BrowserFetch, identifier: str, session: object) -> None:
    reader._main_requests.add(identifier)
    await reader._handle(
        {
            "requestId": identifier,
            "networkId": identifier,
            "request": {"url": f"https://example-forum.com/{identifier}"},
            "resourceType": "Document",
            "frameId": "main",
        },
        cast(Any, session),
    )


async def test_superseded_reload_response_cannot_supply_the_current_documents_headers() -> None:
    gate = PolicyGate(settings(HostPolicy(host="example-forum.com", min_interval_s=0)))
    reader = _reader(gate)
    address = "https://example-forum.com/article"

    async def send(method: str, params: dict[str, Any]) -> dict[str, Any]:
        return {}

    session = SimpleNamespace(send=send)
    request = {"request": {"url": address}, "resourceType": "Document", "frameId": "main"}
    try:
        for identifier in ("original", "reload"):
            await reader._handle({**request, "requestId": identifier}, session)
        await reader._handle(
            {
                **request,
                "requestId": "original",
                "responseStatusCode": 503,
                "responseHeaders": [{"name": "Retry-After", "value": "3600"}],
            },
            session,
        )
        assert reader.response is None
        assert gate.cooldown_past(address, asyncio.get_running_loop().time() + 30)
        await reader._handle(
            {
                **request,
                "requestId": "reload",
                "responseStatusCode": 200,
                "responseHeaders": [{"name": "X-Fixture", "value": "reload"}],
            },
            session,
        )
        assert reader.response == (200, {"x-fixture": "reload"})
    finally:
        await reader.__aexit__()


async def test_overlapping_main_document_admissions_release_every_host_slot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A page can start a second main-frame navigation while the first is still being admitted
    # (meta refresh plus script redirect). Every host slot must be released explicitly: a
    # replaced lease left to garbage collection can fail to close and hold the host forever.
    gate = PolicyGate(settings(HostPolicy(host="example-forum.com", max_concurrency=2)))
    leases: list[object] = []

    def kept(*args: Any, **kwargs: Any) -> Any:
        lease = network_slot(*args, **kwargs)
        leases.append(lease)  # Keeps collection from releasing what the reader dropped.
        return lease

    monkeypatch.setattr("hearth.engine.browser.fetch.network_slot", kept)
    reader = _reader(gate)

    class Session:
        async def send(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
            # Chrome reports the sent request, which acknowledges the dispatch handoff.
            reader._request_extra({"requestId": params["requestId"]})
            return {}

    async with asyncio.timeout(2):
        await asyncio.gather(*(_navigate(reader, name, Session()) for name in ("one", "two")))
    await reader.__aexit__()
    assert len(leases) == 2
    assert gate._active.get("example-forum.com", 0) == 0
    assert "example-forum.com" not in gate._pending_dispatch


async def test_superseded_navigation_cannot_stall_the_next_one() -> None:
    # Chrome cancels a navigation that a newer one replaces; continuing it fails and its
    # dispatch is never acknowledged. The newer navigation must still be admitted.
    gate = PolicyGate(settings(HostPolicy(host="example-forum.com", max_concurrency=2)))
    reader = _reader(gate)

    class Session:
        async def send(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
            if params["requestId"] == "replaced":
                raise Error("Invalid InterceptionId")
            reader._request_extra({"requestId": params["requestId"]})
            return {}

    try:
        async with asyncio.timeout(2):
            await asyncio.gather(
                *(_navigate(reader, name, Session()) for name in ("replaced", "current"))
            )
    finally:
        await reader.__aexit__()
    assert gate._active.get("example-forum.com", 0) == 0
    assert "example-forum.com" not in gate._pending_dispatch
