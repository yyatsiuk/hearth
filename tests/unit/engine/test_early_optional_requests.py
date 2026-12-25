"""Requests nobody waits for never end a page that finishes behind an early reply."""

import asyncio
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import httpx
import pytest

from hearth.cache.store import SQLiteCache
from hearth.config import HostPolicy, RecoverySettings, Settings
from hearth.engine import Engine
from hearth.engine.direct.client import DirectClient
from hearth.engine.result import ScrapeResult
from hearth.models import ScrapeOptions
from hearth.policy.gate import PolicyGate
from hearth.reading.continuation import READ_WHILE_LOADING as META
from hearth.request_context import optional
from tests.support.browser_read import install_browser_read
from tests.support.early_calls import ANSWER, LATER, PAGE, LoadingPage, ask, page

HOST = "docs.example.org"
OTHER = "https://docs.example.org/timetable"


class HoldingPage(LoadingPage):
    """A browser read that keeps a place of its host until it ends; other pages end at once."""

    def __init__(self) -> None:
        super().__init__()
        self.gate: PolicyGate | None = None
        self.offer, self.holds = asyncio.Event(), asyncio.Event()

    async def __call__(
        self, url: str, options: ScrapeOptions, deadline: float, **_: object
    ) -> ScrapeResult:
        if url != PAGE:
            other = page(f"{ANSWER} " * 80, url=url)
            stats = other.stats.model_copy(update={"words": 880})
            return ScrapeResult(other.model_copy(update={"stats": stats}))
        assert self.gate is not None
        async with self.gate.slot(url):
            self.holds.set()
            await self.offer.wait()
            return await super().__call__(url, options, deadline)


async def until(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(3):
        while not condition():  # noqa: ASYNC110 - the gate's line has no event
            await asyncio.sleep(0.005)


async def _public(host: str) -> tuple[str, ...]:
    return ("93.184.215.14",)


@pytest.fixture
async def started(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, request: pytest.FixtureRequest
) -> AsyncIterator[tuple[Engine, HoldingPage, PolicyGate, list[str]]]:
    settings = Settings(
        recovery=RecoverySettings(open_copy=False, archive=False),
        browser_recovery={"enabled": False},
        http_rescue={"after_s": getattr(request, "param", 0)},
        policy=(HostPolicy(host=HOST, max_concurrency=1, min_interval_s=0),),
        policy_defaults={"default_jitter_s": 0},
    )
    plain: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        plain.append(request.url.path)
        return httpx.Response(200, html=f"<main><h1>Ferry</h1><p>{ANSWER}</p></main>")

    gate, reader = PolicyGate(settings, resolver=_public), HoldingPage()
    reader.gate = gate
    engine = Engine(
        settings,
        cache=SQLiteCache(tmp_path / "cache.sqlite"),
        gate=gate,
        passes=None,
        unlock_available=False,
        direct=DirectClient(gate, transport=httpx.MockTransport(answer)),
    )
    engine.http_first._client = DirectClient(gate, transport=httpx.MockTransport(answer))
    install_browser_read(monkeypatch, engine, reader)
    try:
        yield engine, reader, gate, plain
    finally:
        reader.offer.set()
        reader.release.set()
        await engine.close()
        await engine.cache.close()  # type: ignore[attr-defined]


async def _in_line(gate: PolicyGate, reader: HoldingPage) -> None:
    """A request waits for the host's only place, or has already ended the read for it."""
    await until(lambda: bool(gate._queued.get(HOST)) or reader.ended_early > 0)


async def _finishes_and_is_stored(engine: Engine, reader: HoldingPage) -> None:
    await asyncio.sleep(0.05)
    assert reader.ended_early == 0
    reader.release.set()
    await until(lambda: not len(engine.finishing))
    later = await ask(engine)
    assert later.cached and LATER in later.markdown and reader.calls == 1


@pytest.mark.parametrize("started", [0.05], indirect=True)
@pytest.mark.parametrize("first", ["rescue", "reply"])
async def test_the_reads_own_plain_request_does_not_end_it(
    started: tuple[Engine, HoldingPage, PolicyGate, list[str]], first: str
) -> None:
    engine, reader, gate, plain = started
    if first == "reply":
        reader.offer.set()
    asked = asyncio.create_task(ask(engine))
    if first == "rescue":
        await _in_line(gate, reader)
        reader.offer.set()
    assert (await asked).meta[META] == "true"
    await _in_line(gate, reader)
    assert plain == []
    await _finishes_and_is_stored(engine, reader)


@pytest.mark.parametrize("first", ["comparison", "reply"])
async def test_a_background_comparison_waits_for_it(
    started: tuple[Engine, HoldingPage, PolicyGate, list[str]], first: str
) -> None:
    engine, reader, gate, plain = started
    if first == "reply":
        reader.offer.set()
    asked = asyncio.create_task(ask(engine))
    if first == "reply":
        assert (await asked).meta[META] == "true"
    await reader.holds.wait()
    await ask(engine, url=OTHER)
    await _in_line(gate, reader)
    reader.offer.set()
    assert (await asked).meta[META] == "true"
    await _finishes_and_is_stored(engine, reader)
    await engine.http_first.drain()
    assert "/timetable" in plain


@pytest.mark.parametrize("nobody_waits", [True, False])
async def test_only_a_read_somebody_waits_for_takes_its_tab(
    started: tuple[Engine, HoldingPage, PolicyGate, list[str]], nobody_waits: bool
) -> None:
    engine, reader, *_ = started
    reader.offer.set()
    await ask(engine)
    room = engine.finishing.room(HOST, 1)
    await room.acquire()
    token = optional.set(nobody_waits)
    try:
        waiting = asyncio.create_task(room.acquire())
    finally:
        optional.reset(token)
    await asyncio.sleep(0.02)
    assert reader.ended_early == (0 if nobody_waits else 1)
    room.release()
    await waiting


async def test_a_request_somebody_waits_for_still_ends_it(
    started: tuple[Engine, HoldingPage, PolicyGate, list[str]],
) -> None:
    engine, reader, gate, _ = started
    reader.offer.set()
    await ask(engine)
    async with asyncio.timeout(2), gate.slot(OTHER) as admission:
        assert admission.allowed
    assert reader.ended_early == 1
