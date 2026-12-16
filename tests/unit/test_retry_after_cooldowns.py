"""Retry-After belongs to a host, including headers of an unfinished response."""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta, tzinfo
from email.utils import format_datetime

import httpx
import pytest

from hearth.config import PolicySettings, Settings
from hearth.engine.direct.client import DirectClient
from hearth.policy.gate import PolicyGate
from hearth.request_context import request_scope
from tests.support.fake_firecrawl import LocalPeer


async def test_single_block_shares_cooldown_without_changing_bulk_adaptation() -> None:
    now = [0.0]

    async def sleep(delay: float) -> None:
        now[0] += delay

    gate = PolicyGate(
        Settings(policy_defaults=PolicySettings(allow_private_hosts=True)),
        clock=lambda: now[0],
        sleep=sleep,
        random=lambda: 0,
    )
    url = "https://example-forum.com/article"
    gate.record_response(url, status="blocked", http_status=403, latency_s=0.1)
    starts = []
    with request_scope("crawl"):
        for _ in range(2):
            async with gate.slot(url):
                starts.append(now[0])
    assert starts == [0, 0.5]


@pytest.mark.parametrize(
    ("source", "destination", "date"),
    [
        ("scrape", "batch", False),
        ("batch", "crawl", False),
        ("crawl", "scrape", False),
        ("scrape", "crawl", True),
        ("batch", "scrape", True),
        ("crawl", "batch", True),
    ],
)
async def test_retry_after_is_shared_by_every_request_scope(
    source: str, destination: str, date: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [0.0]
    wall_now = datetime(2026, 11, 24, 12, 0, 0, 250_000, tzinfo=UTC)

    class WallClock(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:
            return wall_now

    monkeypatch.setattr("hearth.policy.throttle.datetime", WallClock)

    async def sleep(delay: float) -> None:
        now[0] += delay

    gate = PolicyGate(
        Settings(policy_defaults=PolicySettings(allow_private_hosts=True)),
        clock=lambda: now[0],
        sleep=sleep,
        random=lambda: 0,
    )
    url = "https://example-forum.com/article"
    retry = format_datetime(wall_now + timedelta(seconds=10)) if date else "10"
    with request_scope(source):
        async with gate.slot(url):
            gate.record_response(
                url, status="blocked", http_status=429, retry_after=retry, latency_s=0.1
            )
    with request_scope(destination):
        async with gate.slot(url):
            assert now[0] == (9.75 if date else 10)


async def test_slow_429_body_cannot_delay_cooldown_of_another_request() -> None:
    now = [0.0]
    reading_body, release_body = asyncio.Event(), asyncio.Event()
    starts: list[float] = []

    async def sleep(delay: float) -> None:
        now[0] += delay

    class SlowBody(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            reading_body.set()
            await release_body.wait()
            yield b"Too many requests"

    def respond(request: httpx.Request) -> httpx.Response:
        starts.append(now[0])
        return httpx.Response(
            429 if len(starts) == 1 else 200,
            headers={"Retry-After": "10"} if len(starts) == 1 else {},
            stream=SlowBody() if len(starts) == 1 else httpx.ByteStream(b"Readable content"),
            extensions={"network_stream": LocalPeer()},
        )

    gate = PolicyGate(
        Settings(policy_defaults=PolicySettings(allow_private_hosts=True)),
        clock=lambda: now[0],
        sleep=sleep,
        random=lambda: 0,
    )
    async with DirectClient(gate, transport=httpx.MockTransport(respond)) as client:
        with request_scope("batch"):
            first = asyncio.create_task(client.fetch("http://127.0.0.1/first.txt", timeout=5))
        try:
            await asyncio.wait_for(reading_body.wait(), 10)
            with request_scope("crawl"):
                second = await client.fetch("http://127.0.0.1/second.txt", timeout=5)
            assert second.status == 200
            assert not first.done()
            assert starts == [0, 10]
        finally:
            release_body.set()
            await first
    # The body finishing must not apply the same Retry-After for another ten seconds.
    with request_scope("batch"):
        async with gate.slot("http://127.0.0.1/third.txt"):
            assert now[0] < 12
