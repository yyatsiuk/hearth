"""Which reads share a cold page, and how a place in one is taken and given up."""

import asyncio
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, contextmanager
from contextvars import ContextVar

import pytest

from hearth.engine.ladder.cold_reads import ColdKey, ColdReads, cold_key
from hearth.engine.ladder.signed_in import signed_in_scope
from hearth.models import ScrapeOptions
from hearth.reading.focus import exporting, named_pdf_query, table_preview
from hearth.request_context import (
    checking_page_date,
    copy_host_scope,
    glance,
    larger_feed,
    live_only,
    original_public,
    request_scope,
)

URL = "https://docs.example.org/guide"


@contextmanager
def _set(variable: ContextVar[bool], value: bool) -> Generator[None]:
    token = variable.set(value)
    try:
        yield
    finally:
        variable.reset(token)


def key(url: str = URL, options: ScrapeOptions | None = None, partition: str = "") -> ColdKey:
    made = cold_key(url, options or ScrapeOptions(), partition)
    assert made is not None
    return made


def test_calls_that_differ_only_in_their_time_limit_are_one_read() -> None:
    assert key(options=ScrapeOptions(timeout_s=3)) == key(options=ScrapeOptions(timeout_s=90))
    assert key() == key(options=ScrapeOptions(timeout_s=3))


@pytest.mark.parametrize(
    "other",
    [
        pytest.param({"url": URL + "?page=2"}, id="address"),
        pytest.param({"options": ScrapeOptions(include_images=True)}, id="projection"),
        pytest.param({"options": ScrapeOptions(fallback=True)}, id="paid fallback"),
        pytest.param({"options": ScrapeOptions(first_page=3)}, id="pdf window"),
        pytest.param({"partition": "policy-1:scrape"}, id="route"),
    ],
)
def test_reads_that_would_be_stored_apart_are_not_the_same_read(other: dict[str, object]) -> None:
    assert key(**other) != key()  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("url", "options"),
    [
        pytest.param(URL, ScrapeOptions(fresh=True), id="fresh"),
        pytest.param(URL, ScrapeOptions(screenshots=True), id="screenshots"),
        pytest.param(URL, ScrapeOptions(max_age_s=0), id="freshness demand"),
        pytest.param("https://reader:secret@docs.example.org/guide", ScrapeOptions(), id="login"),
        pytest.param("https://reader@docs.example.org/guide", ScrapeOptions(), id="user name"),
    ],
)
def test_a_read_that_must_not_be_shared_has_no_key(url: str, options: ScrapeOptions) -> None:
    assert cold_key(url, options, "") is None


@pytest.mark.parametrize(
    "scope",
    [
        pytest.param(lambda: request_scope("batch"), id="batch"),
        pytest.param(lambda: request_scope("crawl"), id="crawl"),
        pytest.param(lambda: request_scope("eval"), id="eval"),
        pytest.param(glance, id="glance"),
        pytest.param(live_only, id="live only"),
        pytest.param(lambda: original_public(lambda _: True), id="original public"),
        pytest.param(lambda: copy_host_scope(frozenset({"web.archive.org"})), id="copy hosts"),
        pytest.param(lambda: larger_feed(1_000_000), id="larger feed"),
        pytest.param(lambda: _set(table_preview, True), id="table preview"),
        pytest.param(lambda: _set(named_pdf_query, True), id="pdf query"),
        pytest.param(lambda: _set(checking_page_date, True), id="page date check"),
    ],
)
def test_a_call_that_narrows_or_redirects_its_read_has_no_key(
    scope: Callable[[], AbstractContextManager[None]],
) -> None:
    with scope():
        assert cold_key(URL, ScrapeOptions(), "") is None


@pytest.mark.parametrize(
    "scope",
    [
        pytest.param(lambda: request_scope("scrape"), id="scrape"),
        pytest.param(lambda: exporting(None), id="no export"),
        pytest.param(lambda: signed_in_scope(None), id="no connected read"),
        pytest.param(lambda: copy_host_scope(frozenset()), id="no excluded copy host"),
    ],
)
def test_a_scope_that_sets_a_variable_to_its_idle_value_leaves_the_read_ordinary(
    scope: Callable[[], AbstractContextManager[None]],
) -> None:
    with scope():
        assert cold_key(URL, ScrapeOptions(), "") == key()


class Leader:
    """A caller in its own task that leads `key` until told to end, in the way it is told."""

    def __init__(self, reads: ColdReads, k: ColdKey) -> None:
        self.started, self.end = asyncio.Event(), asyncio.Event()
        self.outcome: BaseException | None = None
        self.task = asyncio.create_task(self._lead(reads, k))

    async def _lead(self, reads: ColdReads, k: ColdKey) -> None:
        with reads.enter(k):
            self.started.set()
            await self.end.wait()
            if self.outcome:
                raise self.outcome

    async def finish(self, outcome: BaseException | None = None) -> None:
        self.outcome = outcome
        self.end.set()
        await asyncio.gather(self.task, return_exceptions=True)


async def test_the_first_caller_leads_and_the_others_follow() -> None:
    reads, k = ColdReads(), key()
    leader = Leader(reads, k)
    await leader.started.wait()
    assert len(reads) == 1
    with reads.enter(k) as follower:
        assert follower.behind
        assert len(reads) == 1  # a follower holds no entry
    await leader.finish()
    assert len(reads) == 0
    with reads.enter(k) as next_leader:
        assert not next_leader.behind  # a finished read is not led again by its old entry


@pytest.mark.parametrize(
    "outcome",
    [None, RuntimeError("failed"), asyncio.CancelledError()],
    ids=["ok", "error", "cancel"],
)
async def test_a_follower_wakes_when_the_leader_ends_however_it_ends(
    outcome: BaseException | None,
) -> None:
    reads, k = ColdReads(), key()
    leader = Leader(reads, k)
    await leader.started.wait()
    with reads.enter(k) as follower:
        waiting = asyncio.create_task(follower.leader_done())
        await asyncio.sleep(0.01)
        assert not waiting.done()
        await leader.finish(outcome)
        async with asyncio.timeout(2):
            await waiting
    assert len(reads) == 0


async def test_a_follower_that_stops_waiting_leaves_the_leader_and_the_others_alone() -> None:
    reads, k = ColdReads(), key()
    leader = Leader(reads, k)
    await leader.started.wait()
    with reads.enter(k) as impatient, reads.enter(k) as patient:
        waiting = asyncio.create_task(impatient.leader_done())
        staying = asyncio.create_task(patient.leader_done())
        await asyncio.sleep(0.01)
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)
        assert not staying.done() and not leader.task.done() and len(reads) == 1
        await leader.finish()
        async with asyncio.timeout(1):
            await staying
    assert len(reads) == 0


async def test_a_place_behind_a_leader_that_already_finished_does_not_wait() -> None:
    # The cache check can miss just before the leader writes; the wake-up must not be lost.
    reads, k = ColdReads(), key()
    leader = Leader(reads, k)
    await leader.started.wait()
    with reads.enter(k) as follower:
        await leader.finish()
    async with asyncio.timeout(1):
        await follower.leader_done()


async def test_a_read_of_the_page_inside_its_own_leader_is_not_a_follower() -> None:
    reads, k = ColdReads(), key()
    with reads.enter(k):
        with reads.enter(k) as inner:
            # It would wait for the read that is waiting for it.
            assert not inner.behind
        # Leaving the inner read does not end the outer one.
        assert len(reads) == 1
        with reads.enter(k) as again:
            assert not again.behind
    assert len(reads) == 0


async def test_a_read_inside_the_leaders_task_never_waits_for_it() -> None:
    reads, k = ColdReads(), key()

    async def inside() -> bool:
        with reads.enter(k) as place:
            return place.behind

    with reads.enter(k):
        # A task started by the leader's ladder inherits its context.
        assert await asyncio.create_task(inside()) is False
    assert len(reads) == 0
    # Outside the leader's context the same read is a follower.
    started, finish = asyncio.Event(), asyncio.Event()

    async def lead() -> None:
        with reads.enter(k):
            started.set()
            await finish.wait()

    leader = asyncio.create_task(lead())
    await started.wait()
    assert await asyncio.create_task(inside()) is True
    finish.set()
    await leader
    assert len(reads) == 0


async def test_a_read_with_no_key_takes_no_place() -> None:
    reads = ColdReads()
    with reads.enter(None) as first, reads.enter(None) as second:
        assert not first.behind and not second.behind
        assert len(reads) == 0
