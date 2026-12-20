"""A gateway error that clears on its own is not the answer: one bounded second read.

The case: a site's front proxy answered one read with 502 and the next read, minutes later,
worked, so the agent was told the page was down. hearth had no second attempt on any tier.
Everything here is synthetic: example.com hosts, scripted readers, a mocked transport.
"""

import asyncio
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import httpx
import pytest

from hearth.config import PolicySettings, Settings
from hearth.engine import Engine
from hearth.engine.direct.client import DirectClient
from hearth.engine.ladder import transient_retry
from hearth.engine.result import ScrapeResult
from hearth.models import BlockInfo, Document, ScrapeOptions
from hearth.output.render import render_document
from hearth.policy.gate import PolicyGate
from hearth.policy.host_pause import HostCooldown
from hearth.request_context import Job, glance, request_scope
from tests.support.engine_defaults import NullCache
from tests.unit.test_fallback_policy import public_dns

URL = "https://pages.example.com/laws/show/17/print"
BODY = "The text of the page, in full, with enough words to be a reading. " * 20


def _doc(status: str, http_status: int | None, kind: str | None = None) -> ScrapeResult:
    block = (
        BlockInfo(kind=kind, evidence=f"HTTP {http_status}", suggestion="Try later")
        if kind
        else None
    )
    return ScrapeResult(
        Document(
            url=URL,
            final_url=URL,
            status=status,  # type: ignore[arg-type]
            http_status=http_status,
            markdown=BODY if status == "ok" else "",
            block=block,
            tier="browser",
            fetched_at=datetime.now(UTC),
        )
    )


def _gateway(status: int = 502) -> ScrapeResult:
    return _doc("error", status, "http_error")


class Waits:
    """Stands in for the sleep between the reads; records it and returns at once."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.seconds: list[float] = []
        monkeypatch.setattr(transient_retry, "pause", self)

    async def __call__(self, seconds: float) -> None:
        self.seconds.append(seconds)


async def _live(
    monkeypatch: pytest.MonkeyPatch,
    reads: list | Callable[..., Awaitable[ScrapeResult]],
    *,
    gate: PolicyGate | None = None,
    retry_on_block: bool = True,
    seconds: float = 30,
    job: Job = "scrape",
    glancing: bool = False,
) -> tuple[ScrapeResult, AsyncMock]:
    def archive(request: httpx.Request) -> httpx.Response:
        # A failed page is offered to the archive; it has no copy.
        assert request.url.host == "archive.org", request.url
        return httpx.Response(200, json={"url": URL, "archived_snapshots": {}})

    gate = gate or PolicyGate(Settings(), resolver=public_dns)
    options = ScrapeOptions()
    public = AsyncMock(side_effect=reads)
    async with Engine(
        cache=NullCache(),
        gate=gate,
        passes=None,
        direct=DirectClient(gate, transport=httpx.MockTransport(archive)),
    ) as engine:
        monkeypatch.setattr(engine.public, "read", public)
        with request_scope(job), glance() if glancing else _nothing():
            result = await engine.page_recovery.live(
                URL, options, time.monotonic() + seconds, retry_on_block, options
            )
    return result, public


class _nothing:
    def __enter__(self) -> None:
        return None

    def __exit__(self, *exc: object) -> None:
        return None


@pytest.mark.parametrize("status", [502, 504])
async def test_a_gateway_error_is_read_once_more_and_the_second_read_answers(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    waits = Waits(monkeypatch)
    result, public = await _live(monkeypatch, [_gateway(status), _doc("ok", 200)])
    assert result.document.ok and result.document.markdown == BODY
    assert public.await_count == 2
    # One short wait between the reads, and the page counts both of them.
    assert waits.seconds == [transient_retry.BASE_WAIT_S]
    assert result.document.diagnostics.attempts == 2


async def test_a_gateway_error_that_stays_is_reported_after_one_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    Waits(monkeypatch)
    result, public = await _live(monkeypatch, [_gateway(), _gateway(), _doc("ok", 200)])
    document = result.document
    assert public.await_count == 2
    assert document.status == "error" and document.http_status == 502
    assert document.block is not None and document.block.kind == "http_error"
    # The reply says the second read was made, so an agent does not repeat it at once.
    assert "HTTP 502" in document.block.evidence
    assert "second read" in document.block.evidence
    assert "second read" in render_document(document)


@pytest.mark.parametrize(
    "failure",
    [
        _doc("error", 500, "http_error"),
        _doc("error", 503, "http_error"),
        # hearth's own rate signal: the host's pause is kept, the read is not repeated.
        _doc("blocked", 503, "rate_limited"),
        _doc("blocked", 429, "rate_limited"),
        _doc("not_found", 404, "http_404"),
        _doc("error", None, "error_page"),
    ],
    ids=["500", "503", "503-rate-limited", "429", "404", "no-status"],
)
async def test_other_failures_are_not_read_again(
    monkeypatch: pytest.MonkeyPatch, failure: ScrapeResult
) -> None:
    Waits(monkeypatch)
    result, public = await _live(monkeypatch, [failure, _doc("ok", 200)])
    assert public.await_count == 1
    assert result.document.status == failure.document.status


async def test_a_host_that_allows_one_attempt_is_read_once(monkeypatch: pytest.MonkeyPatch) -> None:
    Waits(monkeypatch)
    result, public = await _live(monkeypatch, [_gateway(), _doc("ok", 200)], retry_on_block=False)
    assert public.await_count == 1 and not result.document.ok


@pytest.mark.parametrize(
    ("job", "glancing", "reads"),
    [
        ("scrape", False, 2),
        ("batch", False, 2),
        # A crawl would double its load on a host that is failing; an eval is a benchmark;
        # a glance exists to be quick.
        ("crawl", False, 1),
        ("eval", False, 1),
        ("scrape", True, 1),
    ],
)
async def test_only_a_page_someone_asked_for_is_read_again(
    monkeypatch: pytest.MonkeyPatch, job: Job, glancing: bool, reads: int
) -> None:
    Waits(monkeypatch)
    _, public = await _live(monkeypatch, [_gateway(), _doc("ok", 200)], job=job, glancing=glancing)
    assert public.await_count == reads


async def test_a_server_stated_pause_is_waited_out(monkeypatch: pytest.MonkeyPatch) -> None:
    waits = Waits(monkeypatch)
    gate = PolicyGate(Settings(), resolver=public_dns)
    # What the plain and Chrome tiers record from the first response's Retry-After header.
    gate.record_cooldown(URL, "5", http_status=502)
    result, public = await _live(monkeypatch, [_gateway(), _doc("ok", 200)], gate=gate)
    assert result.document.ok and public.await_count == 2
    assert waits.seconds == [pytest.approx(5, abs=0.5)]


@pytest.mark.parametrize("stated", ["600", "30"])
async def test_a_pause_longer_than_the_read_can_wait_is_reported_now(
    monkeypatch: pytest.MonkeyPatch, stated: str
) -> None:
    waits = Waits(monkeypatch)
    gate = PolicyGate(Settings(), resolver=public_dns)
    gate.record_cooldown(URL, stated, http_status=502)
    result, public = await _live(monkeypatch, [_gateway(), _doc("ok", 200)], gate=gate)
    assert public.await_count == 1 and waits.seconds == []
    assert result.document.status == "error" and result.document.http_status == 502


async def test_a_read_without_time_for_another_is_reported_now(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    waits = Waits(monkeypatch)
    result, public = await _live(
        monkeypatch,
        [_gateway(), _doc("ok", 200)],
        seconds=transient_retry.BASE_WAIT_S + transient_retry.MIN_READ_S - 1,
    )
    assert public.await_count == 1 and waits.seconds == []
    assert result.document.http_status == 502


@pytest.mark.parametrize(
    "second",
    [HostCooldown("pages.example.com", 30), RuntimeError("Page.goto: net::ERR_CONNECTION_RESET")],
    ids=["host-cooldown", "error"],
)
async def test_a_second_read_that_fails_leaves_the_first_report(
    monkeypatch: pytest.MonkeyPatch, second: Exception
) -> None:
    Waits(monkeypatch)
    result, public = await _live(monkeypatch, [_gateway(), second])
    assert public.await_count == 2
    assert result.document.status == "error" and result.document.http_status == 502


async def test_a_second_read_that_outlasts_the_deadline_leaves_the_first_report(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    Waits(monkeypatch)
    monkeypatch.setattr(transient_retry, "BASE_WAIT_S", 0.05)
    monkeypatch.setattr(transient_retry, "MIN_READ_S", 0.1)
    monkeypatch.setattr(transient_retry, "RESERVE_S", 0.1)

    calls: list[int] = []

    async def first_fails_then_hangs(*args: object) -> ScrapeResult:
        calls.append(1)
        if len(calls) == 1:
            return _gateway()
        await asyncio.sleep(60)
        raise AssertionError("the deadline should have cut this read")

    started = time.monotonic()
    result, public = await _live(monkeypatch, first_fails_then_hangs, seconds=0.5)
    assert time.monotonic() - started < 2
    assert public.await_count == 2
    assert result.document.status == "error" and result.document.http_status == 502


# The same flow through the real plain-HTTP tier, on a virtual clock: the 502 the real detector
# reports is the one the retry recognizes, and a server's stated pause is kept.
JSON_URL = "http://127.0.0.1/api/laws/17.json"


class Origin:
    def __init__(self, clock: list[float], *answers: httpx.Response) -> None:
        self.clock = clock
        self.answers = list(answers)
        self.starts: list[float] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.method == "GET", request.url
        if request.url.host == "archive.org":
            # A failed page is offered to the archive; it has no copy.
            return httpx.Response(200, json={"url": JSON_URL, "archived_snapshots": {}})
        assert request.url.host == "127.0.0.1", request.url
        self.starts.append(self.clock[0])
        return self.answers.pop(0)


def _bad_gateway(**headers: str) -> httpx.Response:
    return httpx.Response(
        502, headers={"content-type": "text/html", **headers}, text="<h1>502 Bad Gateway</h1>"
    )


async def _plain(
    monkeypatch: pytest.MonkeyPatch, *answers: httpx.Response
) -> tuple[Document, Origin]:
    clock = [0.0]

    async def sleep(seconds: float) -> None:
        clock[0] += seconds

    monkeypatch.setattr(transient_retry, "pause", sleep)
    origin = Origin(clock, *answers)
    settings = Settings(policy_defaults=PolicySettings(allow_private_hosts=True))
    gate = PolicyGate(
        settings, resolver=public_dns, clock=lambda: clock[0], sleep=sleep, random=lambda: 0
    )
    async with Engine(
        settings,
        cache=NullCache(),
        gate=gate,
        passes=None,
        direct=DirectClient(gate, transport=httpx.MockTransport(origin)),
    ) as engine:
        document = await engine.scrape(JSON_URL, ScrapeOptions(fresh=True, browser_recovery=False))
    return document, origin


async def test_a_plain_502_is_read_again_and_the_json_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answered = httpx.Response(200, json={"law": 17, "text": "In force."})
    document, origin = await _plain(monkeypatch, _bad_gateway(), answered)
    assert document.ok and "In force." in document.markdown
    assert origin.starts == [0, transient_retry.BASE_WAIT_S]


async def test_a_plain_502_with_a_retry_after_is_not_asked_again_before_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answered = httpx.Response(200, json={"law": 17, "text": "In force."})
    document, origin = await _plain(monkeypatch, _bad_gateway(**{"retry-after": "5"}), answered)
    assert document.ok
    assert len(origin.starts) == 2 and origin.starts[1] - origin.starts[0] >= 5


async def test_a_plain_502_with_a_long_retry_after_is_reported_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    document, origin = await _plain(
        monkeypatch, _bad_gateway(**{"retry-after": "900"}), httpx.Response(200, json={})
    )
    assert origin.starts == [0]
    assert document.status == "error" and document.http_status == 502


async def test_a_plain_503_is_not_read_again(monkeypatch: pytest.MonkeyPatch) -> None:
    unavailable = httpx.Response(503, headers={"content-type": "text/html"}, text="<h1>503</h1>")
    document, origin = await _plain(monkeypatch, unavailable, httpx.Response(200, json={}))
    assert origin.starts == [0]
    assert document.http_status == 503 and not document.ok
