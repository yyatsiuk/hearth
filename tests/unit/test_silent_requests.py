"""A request with no reply must not hold the rest of its host (docs/DESIGN.md section 7).

Real local sockets: the failures are about what a server does and does not send back.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any, cast

import pytest

from hearth.config import HostPolicy, PolicySettings, Settings
from hearth.engine.browser.fetch import BrowserFetch
from hearth.engine.http_first.client import plain_client
from hearth.policy.gate import PolicyGate
from hearth.request_context import host_place

SILENT_S = 0.2
HEADERS = b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: 9\r\n\r\n"
BODY = b"<p>ok</p>"
PAGE = HEADERS + BODY
TOO_MANY = b"HTTP/1.1 429 Too Many Requests\r\nRetry-After: 30\r\nContent-Length: 0\r\n\r\n"


class Origin:
    """A local server that sends `reply` to every request, or nothing, and counts."""

    def __init__(self, reply: bytes = b"") -> None:
        self.reply = reply
        self.connections = self.requests = self.open = self.peak = 0
        self.writers: list[asyncio.StreamWriter] = []
        self.arrived = asyncio.Event()

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        self.open += 1
        self.peak = max(self.peak, self.open)
        self.writers.append(writer)
        self.arrived.set()
        try:
            while chunk := await reader.read(65536):
                if b"\r\n\r\n" not in chunk:
                    continue  # A TLS hello: this server never speaks TLS.
                self.requests += 1
                writer.write(self.reply)
        except ConnectionError:
            pass  # The client gave up on this connection.
        finally:
            self.open -= 1
            writer.close()

    async def __aenter__(self) -> Origin:
        self.server = await asyncio.start_server(self.serve, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *exc: object) -> None:
        self.server.close()
        for writer in self.writers:
            writer.close()

    def url(self, path: str = "", *, scheme: str = "http") -> str:
        return f"{scheme}://127.0.0.1:{self.port}/{path}"

    async def reached(self, connections: int) -> None:
        async with asyncio.timeout(2):
            while self.connections < connections:
                self.arrived.clear()
                await self.arrived.wait()


def gate(*rules: HostPolicy, spacing: float = 0.0) -> PolicyGate:
    defaults = PolicySettings(
        allow_private_hosts=True,
        default_min_interval_s=spacing,
        default_jitter_s=0,
        silent_after_s=SILENT_S,
    )
    return PolicyGate(Settings(policy_defaults=defaults, policy=rules))


async def cancel(*tasks: asyncio.Task[Any]) -> None:
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


async def test_a_request_stalled_before_it_is_sent_does_not_hold_its_host() -> None:
    # The recorded shape: a TLS handshake that never completes. Headers are never handed over.
    async with Origin() as mute, Origin(PAGE) as good:
        shared = gate()
        async with plain_client(shared) as client:
            stuck = asyncio.create_task(client.fetch(mute.url("a", scheme="https"), timeout=10))
            await mute.reached(1)
            async with asyncio.timeout(2):
                # The same page's render, then other pages of the host.
                async with shared.network_slot(good.url("a")) as render:
                    await render.acknowledge()
                pages = await asyncio.gather(
                    *(client.fetch(good.url(str(n)), timeout=5) for n in range(4))
                )
            assert [page.status for page in pages] == [200] * 4
            assert not stuck.done()
            await cancel(stuck)


async def test_sent_requests_without_a_reply_lend_their_places() -> None:
    async with Origin() as mute, Origin(PAGE) as good:
        shared = gate()
        async with plain_client(shared) as client:
            stuck = [asyncio.create_task(client.fetch(mute.url(name), timeout=10)) for name in "ab"]
            await mute.reached(2)
            async with asyncio.timeout(2):
                page = await client.fetch(good.url(), timeout=5)
            assert page.status == 200
            await cancel(*stuck)


async def test_a_host_that_never_answers_gets_a_bounded_number_of_requests() -> None:
    async with Origin() as mute:
        shared = gate()
        async with plain_client(shared) as client:
            reads = [
                asyncio.create_task(client.fetch(mute.url(str(n)), timeout=10)) for n in range(10)
            ]
            await asyncio.sleep(SILENT_S * 6)
            # Two allowed at once, and as many again lent out.
            assert (mute.requests, mute.peak) == (4, 4)
            await cancel(*reads)


async def test_an_explicit_host_cap_counts_silent_requests() -> None:
    rule = HostPolicy(host="127.0.0.1", max_concurrency=2)
    async with Origin() as mute:
        shared = gate(rule)
        async with plain_client(shared) as client:
            first = asyncio.create_task(client.fetch(mute.url("a", scheme="https"), timeout=10))
            await mute.reached(1)
            rest = [asyncio.create_task(client.fetch(mute.url(name), timeout=10)) for name in "bcd"]
            await asyncio.sleep(SILENT_S * 6)
            # The stalled handoff stops holding the second place; the cap still holds.
            assert (mute.requests, mute.peak) == (1, 2)
            await cancel(first, *rest)


async def test_a_429_pause_still_holds_while_a_request_is_silent() -> None:
    async with Origin() as mute, Origin(TOO_MANY) as limited:
        shared = gate()
        async with plain_client(shared) as client:
            stuck = asyncio.create_task(client.fetch(mute.url("a", scheme="https"), timeout=10))
            await mute.reached(1)
            async with asyncio.timeout(2):
                assert (await client.fetch(limited.url("b"), timeout=5)).status == 429
            with pytest.raises(TimeoutError):
                async with asyncio.timeout(SILENT_S * 3):
                    await client.fetch(limited.url("c"), timeout=5)
            assert limited.requests == 1
            await cancel(stuck)


class Ranked:
    """A page's place in one evidence call, as a host queue sees it."""

    def __init__(self, call: object, rank: int) -> None:
        self.call, self.rank = call, rank

    def key(self, *, urgent: bool) -> tuple[int, ...]:
        return (self.rank,)

    def watch(self, wake: Callable[[], None]) -> Callable[[], None]:
        return lambda: None

    def rendering(self) -> Ranked:
        return self


async def test_waiting_requests_still_start_in_rank_order() -> None:
    call, started = object(), []
    async with Origin() as mute:
        shared = gate(spacing=0.05)

        async def page(rank: int) -> None:
            host_place.set(Ranked(call, rank))
            async with shared.network_slot(f"http://127.0.0.1:1/{rank}") as lease:
                await lease.acknowledge()
                started.append(rank)

        async with plain_client(shared) as client:
            stuck = asyncio.create_task(client.fetch(mute.url("a", scheme="https"), timeout=10))
            await mute.reached(1)
            async with asyncio.timeout(2):
                await asyncio.gather(page(3), page(2), page(1))
            assert started == [1, 2, 3]
            await cancel(stuck)


async def test_a_late_reply_counts_against_the_host_again() -> None:
    shared, url = gate(), "http://127.0.0.1:1/"
    fourth = asyncio.Event()

    async def one_more() -> None:
        async with shared.network_slot(url) as lease:
            await lease.acknowledge()
            fourth.set()

    async with shared.network_slot(url) as slow:
        slow.expect_reply()
        await slow.acknowledge()
        await asyncio.sleep(SILENT_S * 2)
        async with shared.network_slot(url) as second:
            await second.acknowledge()
            async with shared.network_slot(url) as third:
                await third.acknowledge()
                slow.answered()
                waiting = asyncio.create_task(one_more())
                await asyncio.sleep(0.05)
                assert not fourth.is_set()
            await asyncio.sleep(0.05)
            assert not fourth.is_set()  # The late reply and `second` are the host's two.
        async with asyncio.timeout(1):
            await waiting
    assert shared._active["127.0.0.1"] == 0 and not shared._lent.get("127.0.0.1")


async def test_a_plain_read_holds_its_place_again_once_the_headers_are_in() -> None:
    send_headers, send_body = asyncio.Event(), asyncio.Event()

    async def slow(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        await send_headers.wait()
        writer.write(HEADERS)
        await send_body.wait()
        writer.write(BODY)
        writer.close()

    shared = gate()
    async with await asyncio.start_server(slow, "127.0.0.1", 0) as server:
        url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/"
        async with plain_client(shared) as client:
            read = asyncio.create_task(client.fetch(url, timeout=5))
            await asyncio.sleep(SILENT_S * 2)
            assert (shared._active["127.0.0.1"], shared._lent["127.0.0.1"]) == (0, 1)
            send_headers.set()
            await asyncio.sleep(SILENT_S)
            assert (shared._active["127.0.0.1"], shared._lent["127.0.0.1"]) == (1, 0)
            send_body.set()
            assert (await read).body == BODY


async def test_a_navigation_without_a_reply_lends_its_place() -> None:
    shared = gate()
    reader = BrowserFetch(cast(Any, None), shared, "http://127.0.0.1:1/")
    reader._main_frame = "main"
    reader._main_requests.add("page")

    class Session:
        async def send(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
            reader._request_extra({"requestId": "page", "resourceIPAddressSpace": "Local"})
            return {}

    request: dict[str, Any] = {
        "requestId": "page",
        "networkId": "page",
        "request": {"url": "http://127.0.0.1:1/"},
        "resourceType": "Document",
        "frameId": "main",
    }
    try:
        await reader._handle(request, Session())
        await asyncio.sleep(SILENT_S * 2)
        assert shared._active["127.0.0.1"] == 0
        response = {"responseStatusCode": 200, "responseHeaders": []}
        await reader._handle({**request, **response}, Session())
        assert shared._active["127.0.0.1"] == 1
    finally:
        await reader._release_main()
    assert shared._active["127.0.0.1"] == 0 and not shared._lent.get("127.0.0.1")
