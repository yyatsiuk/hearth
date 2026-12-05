"""A timeout or a reset is answered from memory for two minutes (docs/DESIGN.md 5)."""

import asyncio
import time
from datetime import UTC, datetime, timedelta

import pytest

from hearth.config import Settings
from hearth.engine.ladder.recent_failures import RecentFailures
from hearth.engine.router import Engine
from hearth.models import BlockInfo, Diagnostics, Document, ScrapeOptions
from hearth.output.render import render_document
from hearth.reading.request_budget import current_budget
from hearth.request_context import request_scope
from hearth.search.deep import read_pages
from hearth.search.snippet_parts import UNREAD
from tests.support.engine_defaults import NullCache, SchemeGate
from tests.support.public_ladder import ScriptedPublicEngine

URL = "https://slow.example.org/live/flight"


def failed(kind: str, status: str = "error") -> Document:
    return Document(
        url=URL,
        final_url=URL,
        status=status,  # type: ignore[arg-type]
        fetched_at=datetime.now(UTC),
        block=BlockInfo(kind=kind, evidence=kind, suggestion="x"),
    )


async def test_a_timeout_is_answered_until_two_minutes_pass() -> None:
    memory = RecentFailures(ttl_s=0.2)
    memory.remember(URL, failed("timeout"), ScrapeOptions(timeout_s=30))
    answer = memory.answer(URL, ScrapeOptions())
    assert answer is not None and answer.cached and answer.meta["recent_failure"] == "true"
    assert answer.block and answer.block.kind == "timeout"
    await asyncio.sleep(0.25)
    assert memory.answer(URL, ScrapeOptions()) is None


@pytest.mark.parametrize(
    "options",
    [ScrapeOptions(fresh=True), ScrapeOptions(timeout_s=60), ScrapeOptions(timeout_s=30.5)],
    ids=["fresh", "longer", "a-little-longer"],
)
def test_fresh_or_more_time_asks_again(options: ScrapeOptions) -> None:
    memory = RecentFailures()
    memory.remember(URL, failed("timeout"), ScrapeOptions(timeout_s=30))
    assert memory.answer(URL, options) is None


def test_a_read_given_less_time_is_answered_too() -> None:
    memory = RecentFailures()
    memory.remember(URL, failed("connection_reset", "blocked"), ScrapeOptions(timeout_s=30))
    assert memory.answer(URL, ScrapeOptions(timeout_s=8)) is not None


@pytest.mark.parametrize(
    "outcome",
    [failed("cloudflare_challenge", "blocked"), failed("http_404", "not_found"), failed("dns")],
)
def test_other_outcomes_are_not_remembered_and_clear_the_address(outcome: Document) -> None:
    memory = RecentFailures()
    memory.remember(URL, failed("timeout"), ScrapeOptions(timeout_s=30))
    memory.remember(URL, outcome, ScrapeOptions(timeout_s=30))
    assert memory.answer(URL, ScrapeOptions()) is None
    memory.remember(URL, outcome, ScrapeOptions(timeout_s=30))
    assert memory.answer(URL, ScrapeOptions()) is None


def test_deadline_skipped_block_clears_older_timeout() -> None:
    memory = RecentFailures()
    short, longer = ScrapeOptions(timeout_s=10), ScrapeOptions(timeout_s=30)
    memory.remember(URL, failed("timeout"), short)
    assert memory.answer(URL, short) is not None and memory.answer(URL, longer) is None
    blocked = failed("cloudflare_challenge", "blocked").model_copy(
        update={"diagnostics": Diagnostics(warnings=("fallback_skipped_deadline",))}
    )
    memory.remember(URL, blocked, longer)
    assert memory.answer(URL, short) is None


class Slow(ScriptedPublicEngine):
    """A page that runs out of time once it has reached the site, counting its reads."""

    reads = 0
    reaches_site = True

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(*args, **kwargs)
        self.page_recovery._signed_in = self.signed_in  # type: ignore[method-assign]

    async def read_public(self, url, options, deadline, retry_on_block):  # type: ignore[no-untyped-def]
        assert url == URL
        self.reads += 1
        budget = current_budget.get()
        assert budget is not None
        if self.reaches_site:
            budget.timing.site.start()
            budget.timing.site.stop()
        raise TimeoutError

    async def signed_in(self, url, options, deadline, failed, retry_on_block):  # type: ignore[no-untyped-def]
        return failed


async def _read(engine: Engine, options: ScrapeOptions) -> tuple[Document, float]:
    started = time.monotonic()
    document = await engine.scrape(URL, options)
    return document, time.monotonic() - started


async def test_a_second_read_answers_at_once_and_fresh_asks_again() -> None:
    async with Slow(Settings(), cache=NullCache(), gate=SchemeGate(), passes=None) as engine:
        first, _ = await _read(engine, ScrapeOptions())
        assert first.status == "error" and first.block and first.block.kind == "timeout"
        assert "answers from memory for two minutes" in first.block.suggestion
        second, took = await _read(engine, ScrapeOptions())
        assert engine.reads == 1 and took < 0.5
        assert second.cached and second.block == first.block
        reply = render_document(second)
        assert "Status: ERROR (timeout) (remembered, " in reply
        assert "fresh=true or a longer timeout asks the site again" in reply
        # A batch and an evidence call's reads go through the same engine and memory.
        with request_scope("batch"):
            await engine.scrape(URL, ScrapeOptions())
        assert engine.reads == 1
        await engine.scrape(URL, ScrapeOptions(fresh=True))
        assert engine.reads == 2
        await engine.scrape(URL, ScrapeOptions(timeout_s=45))
        assert engine.reads == 3


async def test_a_timeout_that_never_reached_the_site_is_not_remembered() -> None:
    async with Slow(Settings(), cache=NullCache(), gate=SchemeGate(), passes=None) as engine:
        engine.reaches_site = False
        first = await engine.scrape(URL, ScrapeOptions())
        await engine.scrape(URL, ScrapeOptions())
    assert engine.reads == 2
    assert first.block and "answers from memory" not in first.block.suggestion


def test_the_age_of_a_remembered_failure_is_in_seconds() -> None:
    document = failed("timeout").model_copy(
        update={
            "cached": True,
            "meta": {"recent_failure": "true"},
            "fetched_at": datetime.now(UTC) - timedelta(seconds=40),
        }
    )
    assert "(remembered, 40 s old; fresh=true or a longer timeout" in render_document(document)


async def test_window_reuse_remembers_why_a_read_timed_out() -> None:
    class Exhausted(Slow):
        async def read_public(self, url, options, deadline, retry_on_block):
            budget = current_budget.get()
            assert budget is not None
            budget.timing.seen = "no_response"
            return await super().read_public(url, options, deadline, retry_on_block)

    async with Exhausted(Settings(), cache=NullCache(), gate=SchemeGate(), passes=None) as engine:
        first = await read_pages(engine, [URL], 10, verify_dates=True)
        again = await read_pages(engine, [URL], 10, verify_dates=True)
        assert engine.reads == 1 and again.documents[URL].cached
        assert first.date_gaps == again.date_gaps == {URL: UNREAD}
