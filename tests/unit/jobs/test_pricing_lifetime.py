"""A job call owns every pay read, including those started before all listings arrive."""

import asyncio

import pytest
from tests.unit.jobs.fixtures import STAMP, TODAY, posting, query

from hearth.models import Document
from hearth.offers.cars.contracts import ReadTarget
from hearth.offers.jobs.contracts import Job
from hearth.offers.jobs.pricing import Pricing


def _job(key: str) -> Job:
    row = posting("simplyhired", key, "Acme", "Remote")
    return Job(key=key, postings=(row,), status="match")


@pytest.mark.parametrize("first", ["same-batch", "early-fails", "late-fails"])
async def test_failed_pricing_read_joins_sibling_before_returning(first: str) -> None:
    failing, slow = _job("Engineer A"), _job("Engineer B")
    failure = ValueError("posting read failed")
    started = asyncio.Event()
    release = asyncio.Event()
    stopped = asyncio.Event()

    async def read(target: ReadTarget) -> Document:
        if target.url == failing.postings[0].url:
            await started.wait()
            raise failure
        assert target.url == slow.postings[0].url
        started.set()
        try:
            await release.wait()
        finally:
            await asyncio.sleep(0)  # The reader's async cleanup must finish before return.
            stopped.set()
        return Document(url=target.url, final_url=target.url, status="not_found", fetched_at=STAMP)

    prices = Pricing(read, lambda: 100.0, query("Engineer"))
    if first != "same-batch":
        prices.start((failing if first == "early-fails" else slow,))
    try:
        async with asyncio.timeout(5):
            with pytest.raises(ValueError) as caught:
                await prices.finish((failing, slow), (failing, slow), TODAY)
        assert caught.value is failure
        assert stopped.is_set(), f"posting read still active after {first} failure"
    finally:
        release.set()
        if started.is_set():
            await asyncio.wait_for(stopped.wait(), timeout=5)


@pytest.mark.parametrize("cancel_again", [False, True], ids=["single-cancel", "double-cancel"])
async def test_cancelling_pricing_preserves_a_posting_read_finalizer(cancel_again: bool) -> None:
    fast, slow = _job("Engineer A"), _job("Engineer B")
    fast_started, slow_started = asyncio.Event(), asyncio.Event()
    fast_done, slow_cleaning = asyncio.Event(), asyncio.Event()
    allow_cleanup, cleanup_finished = asyncio.Event(), asyncio.Event()

    async def read(target: ReadTarget) -> Document:
        if target.url == fast.postings[0].url:
            current = asyncio.current_task()
            assert current is not None
            current.add_done_callback(lambda _: fast_done.set())
            fast_started.set()
            await asyncio.Event().wait()
        else:
            slow_started.set()
            try:
                await asyncio.Event().wait()
            finally:
                slow_cleaning.set()
                await allow_cleanup.wait()
                cleanup_finished.set()
        raise AssertionError("read should have been cancelled")

    prices = Pricing(read, lambda: 100.0, query("Engineer"))
    rows = (fast, slow)
    task = asyncio.create_task(prices.finish(rows, rows, TODAY))
    try:
        async with asyncio.timeout(5):
            await asyncio.gather(fast_started.wait(), slow_started.wait())
            task.cancel()
            await asyncio.gather(fast_done.wait(), slow_cleaning.wait())
            if cancel_again:
                task.cancel()
            allow_cleanup.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert cleanup_finished.is_set(), "posting read finalizer was cancelled again"
    finally:
        allow_cleanup.set()
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
