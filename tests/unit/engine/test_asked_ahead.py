"""A page's plain request sent before its read begins (docs/DESIGN.md section 10, Asked ahead)."""

import asyncio

import pytest

from hearth.engine import Engine
from hearth.engine.http_first.ahead import NOT_ASKED, Ahead, AskedAhead, asked_ahead
from hearth.engine.http_first.controller import HTTPFirst
from hearth.models import ScrapeOptions
from hearth.ports import Admission
from hearth.request_context import current_job
from tests.support.engine_defaults import SchemeGate
from tests.unit.engine.test_http_first_router import HOST, ON, Site, trust

OPTIONS = ScrapeOptions(fresh=True)


async def test_the_read_takes_the_request_already_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    site = Site(monkeypatch)
    async with Engine(ON, gate=SchemeGate(), passes=None) as engine:
        await trust(engine)
        call = AskedAhead(lambda url: engine.ask_ahead(url, OPTIONS), 5)
        asked_ahead.set(call)
        assert call.begin(HOST + "/a")
        await asyncio.wait_for(site.asked.wait(), 5)
        document = await engine.scrape(HOST + "/a", OPTIONS)
        assert "promotes the standby" in document.markdown and document.tier == "direct"
        assert call.used == 1
        # Taken once: the same page read again is asked for again.
        await engine.scrape(HOST + "/a", OPTIONS)
    assert site.requests == [HOST + "/a"] * 2
    assert site.renders == []


async def test_the_request_keeps_the_pace_of_the_read_it_is_sent_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The gate applies a host's learned pace and crawl delay to bulk work alone (gate._limits).
    jobs: list[str] = []

    class JobGate(SchemeGate):
        async def allows(self, url: str) -> Admission:
            jobs.append(current_job.get())
            return await super().allows(url)

    Site(monkeypatch)
    async with Engine(ON, gate=JobGate(), passes=None) as engine:
        ahead = engine.ask_ahead(HOST + "/a", OPTIONS)
        assert ahead is not None and ahead.task is not None
        assert not isinstance(await ahead.task, str)
    assert jobs and set(jobs) == {"batch"}
    assert current_job.get() == "scrape"


async def test_a_request_no_read_takes_ends_and_reads_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch)
    site.gate = asyncio.Event()  # the site never answers
    async with Engine(ON, gate=SchemeGate(), passes=None) as engine:
        await trust(engine)
        call = AskedAhead(lambda url: engine.ask_ahead(url, OPTIONS), 5)
        assert call.begin(HOST + "/a")
        await asyncio.wait_for(site.asked.wait(), 5)
        left = call.drop()
        await asyncio.gather(*left, return_exceptions=True)
        assert [task.cancelled() for task in left] == [True]
    assert site.events == ["plain", "plain cancelled"]


async def test_an_address_policy_refuses_is_not_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    site = Site(monkeypatch)
    async with Engine(ON, gate=SchemeGate(), passes=None) as engine:
        assert engine.ask_ahead("file:///etc/hosts", OPTIONS) is None
        monkeypatch.setattr(engine.http_first, "eligible", _never)
        ahead = engine.ask_ahead(HOST + "/a", OPTIONS)
        assert ahead is not None and ahead.task is not None
        assert await ahead.task == NOT_ASKED
    assert site.requests == []


async def _never(*_: object) -> bool:
    return False


async def test_chrome_waits_for_an_answer_that_is_here_to_be_read() -> None:
    ahead = Ahead(HOST + "/a")
    ahead.sent.set()
    ahead.task = asyncio.create_task(asyncio.sleep(0.05, "answer"))
    call = AskedAhead(lambda _: ahead, 1)
    asked_ahead.set(call)
    assert call.begin(ahead.url)
    await asyncio.sleep(0.02)
    # Still on its way: the wait counts from when the request left.
    assert HTTPFirst._still_held(ahead.url, 0.01) == 0
    await ahead.task
    assert HTTPFirst._still_held(ahead.url, 0.01) == 0.01
