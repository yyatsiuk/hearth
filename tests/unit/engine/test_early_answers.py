"""A read that outlives its reply: who may have its page, and what ends it.

The browser read is a test double that offers its text at once and finishes on command; the
ladder, the cache rules, the registry and the daemon's owner of the read are the real ones.
"""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from hearth.cache.store import SQLiteCache
from hearth.config import RecoverySettings, Settings
from hearth.engine import Engine
from hearth.engine.direct.client import DirectClient
from hearth.engine.ladder.signed_in import after_check
from hearth.models import BlockInfo
from hearth.output.document import render_document
from hearth.raw_resource import RawResource
from hearth.reading.continuation import READ_WHILE_LOADING as META
from tests.support.browser_read import install_browser_read
from tests.support.early_calls import ANSWER, LATER, PAGE, LoadingPage, ask, page
from tests.support.engine_defaults import SchemeGate


def no_network(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"unexpected request {request.url}")


type Make = Callable[..., Awaitable[Engine]]


@pytest.fixture
async def engine_for(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[Make]:
    engines: list[Engine] = []

    async def make(reader: LoadingPage, **settings: Any) -> Engine:
        gate = SchemeGate()
        engine = Engine(
            Settings(
                recovery=RecoverySettings(open_copy=False, archive=False),
                browser_recovery={"enabled": False},
                **settings,
            ),
            cache=SQLiteCache(tmp_path / "cache.sqlite"),
            gate=gate,
            passes=None,
            unlock_available=False,
            direct=DirectClient(gate, transport=httpx.MockTransport(no_network)),
        )
        install_browser_read(monkeypatch, engine, reader)
        engines.append(engine)
        return engine

    yield make
    for engine in engines:
        await engine.close()
        await engine.cache.close()  # type: ignore[attr-defined]


async def until(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(3):
        while not condition():  # noqa: ASYNC110 - no event exists for a registry's length
            await asyncio.sleep(0.005)


async def test_the_reply_leaves_early_and_only_the_finished_page_is_stored(
    engine_for: Make,
) -> None:
    reader = LoadingPage()
    engine = await engine_for(reader)
    early = await ask(engine)
    assert early.markdown == ANSWER and early.meta[META] == "true"
    assert "Read while the page was still loading" in render_document(early)
    assert len(engine.finishing) == 1

    reader.release.set()
    await until(lambda: not len(engine.finishing))
    later = await ask(engine)
    assert later.cached and LATER in later.markdown and META not in later.meta
    assert "still loading" not in render_document(later)
    assert reader.calls == 1


@pytest.mark.parametrize("question", ["Where are tickets sold?", None])
async def test_a_second_question_waits_for_the_running_read(
    engine_for: Make, question: str | None
) -> None:
    reader = LoadingPage()
    engine = await engine_for(reader)
    await ask(engine)
    second = asyncio.create_task(ask(engine, question, session=2))
    await asyncio.sleep(0.05)
    assert not second.done() and reader.calls == 1
    reader.release.set()
    document = await second
    assert LATER in document.markdown and META not in document.meta
    assert reader.calls == 1


@pytest.mark.parametrize("options", [{"fresh": True}, {"mode": "full"}, {"max_age_s": 0}])
async def test_a_read_that_asks_for_something_else_does_not_join(
    engine_for: Make, options: dict[str, Any]
) -> None:
    reader = LoadingPage()
    engine = await engine_for(reader)
    await ask(engine)
    second = asyncio.create_task(ask(engine, **options))
    await until(lambda: reader.calls == 2)
    reader.release.set()
    await second


NO_STORE = RawResource(
    url=PAGE,
    final_url=PAGE,
    status=200,
    headers={"cache-control": "private, no-store"},
    body=b"",
    fetched_at=datetime.now(UTC),
)


@pytest.mark.parametrize("joins", [True, False], ids=["while-it-runs", "afterwards"])
@pytest.mark.parametrize("other", [2, None], ids=["another-agent", "command-line"])
async def test_a_no_store_page_reaches_nobody_the_cache_would_refuse(
    engine_for: Make, other: int | None, joins: bool
) -> None:
    reader = LoadingPage(raw=NO_STORE)
    engine = await engine_for(reader)
    await ask(engine, session=1)
    if not joins:
        reader.release.set()
        await until(lambda: not len(engine.finishing))
    refused = asyncio.create_task(ask(engine, session=other))
    await asyncio.sleep(0.05)
    reader.release.set()
    assert not (await refused).cached
    assert reader.calls == 2, "this caller read the page for itself"


async def test_a_no_store_page_answers_its_own_session_again(engine_for: Make) -> None:
    reader = LoadingPage(raw=NO_STORE)
    engine = await engine_for(reader)
    await ask(engine, session=1)
    again = asyncio.create_task(ask(engine, session=1))
    await asyncio.sleep(0.05)
    reader.release.set()
    document = await again
    assert document.cached and LATER in document.markdown and reader.calls == 1


async def test_a_caller_that_leaves_before_the_reply_ends_the_read(engine_for: Make) -> None:
    reader = LoadingPage(offers=False)
    engine = await engine_for(reader)
    call = asyncio.create_task(ask(engine))
    await reader.begun.wait()
    call.cancel()
    await asyncio.wait({call})
    assert call.cancelled() and reader.ended_early == 1
    assert len(engine.finishing) == 0


async def test_a_joined_caller_that_leaves_does_not_end_the_read(engine_for: Make) -> None:
    reader = LoadingPage()
    engine = await engine_for(reader)
    await ask(engine)
    joined = asyncio.create_task(ask(engine))
    await asyncio.sleep(0.05)
    joined.cancel()
    await asyncio.wait({joined})
    assert len(engine.finishing) == 1 and reader.ended_early == 0


async def test_shutdown_ends_the_read(engine_for: Make) -> None:
    reader = LoadingPage()
    engine = await engine_for(reader)
    await ask(engine)
    await engine.close()
    assert reader.ended_early == 1 and len(engine.finishing) == 0


async def test_a_read_that_needs_the_tab_ends_it_at_once(engine_for: Make) -> None:
    reader = LoadingPage()
    engine = await engine_for(reader, browser={"max_tabs": 1})
    await engine.finishing.tabs.acquire()
    await ask(engine)
    waiting = asyncio.create_task(engine.finishing.tabs.acquire())
    await until(lambda: reader.ended_early == 1)
    engine.finishing.tabs.release()
    await waiting


async def test_a_read_already_waiting_for_a_tab_goes_first(engine_for: Make) -> None:
    reader = LoadingPage()
    engine = await engine_for(reader, browser={"max_tabs": 1})
    await engine.finishing.tabs.acquire()
    waiting = asyncio.create_task(engine.finishing.tabs.acquire())
    await asyncio.sleep(0)
    early = await ask(engine)
    assert early.markdown == ANSWER
    await until(lambda: reader.ended_early == 1)
    engine.finishing.tabs.release()
    await waiting


async def test_a_request_that_needs_the_hosts_place_ends_it(engine_for: Make) -> None:
    reader = LoadingPage()
    engine = await engine_for(reader)
    await ask(engine)
    engine.finishing.host_wanted("other.example.org")
    await asyncio.sleep(0.02)
    assert reader.ended_early == 0
    engine.finishing.host_wanted("docs.example.org")
    await until(lambda: reader.ended_early == 1)


BLOCKED = page("", status="blocked").model_copy(
    update={"block": BlockInfo(kind="http_403", evidence="refused", suggestion="stop")}
)


@pytest.mark.parametrize(
    "failure",
    [
        RuntimeError("net::ERR_NAME_NOT_RESOLVED"),
        TimeoutError("Timeout 15000ms exceeded."),
        BLOCKED,
    ],
    ids=["gone", "timed-out", "blocked"],
)
async def test_a_page_that_fails_behind_the_reply_calls_no_other_reader(
    engine_for: Make, monkeypatch: pytest.MonkeyPatch, failure: Any
) -> None:
    reader = LoadingPage(failure)
    engine = await engine_for(reader)
    helped: list[str] = []

    async def helper(*_: object, **__: object) -> Any:
        helped.append("called")

    with monkeypatch.context() as patched:
        patched.setattr(engine.page_recovery.copies, "read", helper)
        patched.setattr(engine.page_recovery.challenge, "recover", helper)
        patched.setattr(engine._fallback, "recover", helper)
        token = after_check.set(helper)
        try:
            early = await ask(engine)
        finally:
            after_check.reset(token)
        assert early.ok
        reader.release.set()
        await until(lambda: not len(engine.finishing))
    assert helped == []
    # The failure is not remembered: the next question reads the page.
    reader.finished = page(f"{ANSWER}\n\n{LATER}")
    again = await ask(engine)
    assert again.ok and not again.cached and reader.calls == 2


async def test_the_deadline_ends_the_read_and_leaves_no_failure(engine_for: Make) -> None:
    reader = LoadingPage()
    engine = await engine_for(reader)
    early = await ask(engine, timeout_s=0.4)
    assert early.ok
    await until(lambda: reader.ended_early == 1 and not len(engine.finishing))
    reader.release.set()
    again = await ask(engine, timeout_s=0.4)
    assert again.ok and reader.calls == 2
