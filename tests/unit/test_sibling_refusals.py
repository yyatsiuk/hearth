"""One host's certain refusal ends its siblings (docs/DESIGN.md section 5, Failing fast)."""

import asyncio
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hearth.answers.evidence.read_set import ReadSet
from hearth.config import Settings
from hearth.daemon.batch import _BatchConnected, _PageAttempt, batch_scrape
from hearth.engine.ladder.sibling_refusals import SIBLING, HostRefusals, host_refusals
from hearth.engine.result import ScrapeResult
from hearth.engine.router import Engine
from hearth.models import BlockInfo, Document, ScrapeOptions
from hearth.output.render import render_document
from hearth.policy.gate import PolicyGate
from hearth.reading.request_budget import current_budget
from hearth.tools.requests import BatchRequest
from tests.support.engine_defaults import NullCache, SchemeGate
from tests.support.fake_engine import page

FIRST = "https://tickets.example-forum.com/series/1"
SECOND = "https://tickets.example-forum.com/series/2"
OTHER = "https://docs.example.org/guide"


def refused(url: str, kind: str = "cloudflare_challenge", status: int = 403) -> Document:
    return Document(
        url=url,
        final_url=url,
        status="blocked",
        http_status=status,
        fetched_at=datetime.now(UTC),
        block=BlockInfo(kind=kind, evidence="cf-mitigated: challenge", suggestion="x"),
    )


def test_a_certain_refusal_answers_the_hosts_other_addresses_only() -> None:
    refusals = HostRefusals()
    first = refused(FIRST)
    assert first.block is not None
    step = f"Ask the user to run `hearth unlock {FIRST}`, then retry once."
    refusals.record(
        first.model_copy(update={"block": first.block.model_copy(update={"suggestion": step})})
    )
    answer = refusals.answer(SECOND, ScrapeOptions())
    assert answer is not None and answer.url == SECOND and answer.cached
    assert answer.block and answer.block.kind == "cloudflare_challenge"
    assert f"The same host refused {FIRST} a moment ago" in answer.block.evidence
    assert answer.meta == {SIBLING: FIRST}
    assert (
        answer.block.suggestion == f"Ask the user to run `hearth unlock {SECOND}`, then retry once."
    )
    assert "(the same host refused another address" in render_document(answer)
    assert refusals.answer(OTHER, ScrapeOptions()) is None  # another host
    assert refusals.answer("https://example-forum.com/series/2", ScrapeOptions()) is None
    assert refusals.answer(SECOND, ScrapeOptions(fresh=True)) is None
    assert refusals.answer(FIRST, ScrapeOptions()) is None  # the address read itself


@pytest.mark.parametrize(
    "document",
    [
        refused(FIRST, "http_403"),
        refused(FIRST, "http_401", 401),  # a short address refused while the full one reads
        refused(FIRST, "rate_limited", 503),  # the host pause scopes a rate limit itself
        refused(FIRST).model_copy(update={"cached": True}),
        page(FIRST),
    ],
    ids=["bare-403", "bare-401", "rate-limit", "remembered", "ok"],
)
def test_only_a_fresh_certain_refusal_speaks_for_its_host(document: Document) -> None:
    refusals = HostRefusals()
    refusals.record(document)
    assert refusals.answer(SECOND, ScrapeOptions()) is None


class Refusing(Engine):
    """The first address is refused at once; the second's render ends later; copies are slow."""

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(*args, **kwargs)  # type: ignore[arg-type]
        self.browser_reader.read = self.render  # type: ignore[method-assign]
        self.page_recovery.copies.read = self.read_copy  # type: ignore[method-assign]
        self.copies: list[str] = []

    async def render(self, url, options, deadline, **kwargs):  # type: ignore[no-untyped-def]
        if url == OTHER:
            return ScrapeResult(page(url, text="A guide to the harbour. " * 30))
        await asyncio.sleep(0.05 if url == FIRST else 0.4)
        return ScrapeResult(refused(url))

    async def read_copy(self, url, options, deadline, failed):  # type: ignore[no-untyped-def]
        if failed.document.status == "blocked":  # the copy routes run for a refusal only
            self.copies.append(url)
            await asyncio.sleep(0.2 if url == FIRST else 2.0)
        return failed


async def test_in_a_batch_the_second_address_stops_at_its_next_step(tmp_path: Path) -> None:
    settings = Settings(http_first={"enabled": False})
    async with Refusing(settings, cache=NullCache(), gate=SchemeGate(), passes=None) as engine:
        started = time.monotonic()
        first, second, other = await batch_scrape(
            engine, BatchRequest(urls=(FIRST, SECOND, OTHER), cwd=str(tmp_path)), settings
        )
        took = time.monotonic() - started
    assert first.status == "blocked" and not first.meta.get(SIBLING)
    # The second address was refused too; it did not pay its own copy lookup.
    assert second.status == "blocked" and second.meta.get(SIBLING) == FIRST
    assert engine.copies == [FIRST] and took < 1.5, (engine.copies, took)
    assert other.ok and "harbour" in other.markdown


async def test_the_owner_browser_queue_skips_an_address_whose_host_refused() -> None:
    gate = PolicyGate(Settings(connected_any_site={"enabled": True}))

    class Browser:
        def __init__(self) -> None:
            self.gate = gate

        async def scrape(self, *args: object, **kwargs: object) -> Document:
            raise AssertionError("a refused host's other address must not open the owner's tab")

    batch = _BatchConnected(Browser(), asyncio.get_running_loop().time() + 60)  # type: ignore[arg-type]
    attempt = _PageAttempt(batch, 1, refused(SECOND), 30)
    refusals = HostRefusals()
    refusals.record(refused(FIRST))
    token = host_refusals.set(refusals)
    try:
        skipped = await attempt.scrape(SECOND, ScrapeOptions(), automatic=True, after="check")
    finally:
        host_refusals.reset(token)
    assert not skipped.ok and "same host refusing another address" in attempt.skipped


async def test_an_evidence_calls_pages_share_one_memory_of_refusals() -> None:
    seen: list[HostRefusals | None] = []

    class Pages:
        async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
            seen.append(host_refusals.get())
            return page(url, text="Opening hours are posted daily. " * 10)

        async def close(self) -> None:
            return None

    now = asyncio.get_running_loop().time()
    for _ in range(2):
        reads = ReadSet(Pages(), [FIRST, SECOND], pages=2, deadline=now + 5, prefer_until=now + 1)  # type: ignore[arg-type]
        await reads.read()
    first_call, second_call = seen[:2], seen[2:]
    assert all(scope is not None for scope in seen)
    assert first_call[0] is first_call[1] and second_call[0] is second_call[1]
    assert first_call[0] is not second_call[0]  # one call's refusals end with the call


@pytest.mark.parametrize("cached", [False, True])
async def test_queued_batch_row_ends_when_another_address_is_refused(
    tmp_path: Path, cached: bool
) -> None:
    queued = asyncio.Event()
    cancelled = asyncio.Event()

    class Cache(NullCache):
        async def get(self, url: str, options: ScrapeOptions) -> Document | None:
            return refused(url) if cached and url == SECOND else None

    async def wait_for_host() -> None:
        queued.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    class Queued(Refusing):
        async def render(self, url, options, deadline, **kwargs):  # type: ignore[no-untyped-def]
            if url == FIRST:
                await queued.wait()
                return ScrapeResult(refused(url))
            assert not cached
            await wait_for_host()

        async def read_copy(self, url, options, deadline, failed):  # type: ignore[no-untyped-def]
            if url == SECOND:
                assert cached
                await wait_for_host()
            return failed

    settings = Settings(http_first={"enabled": False})
    async with Queued(settings, cache=Cache(), gate=SchemeGate(), passes=None) as engine:
        async with asyncio.timeout(2):
            first, second = await batch_scrape(
                engine, BatchRequest(urls=(FIRST, SECOND), cwd=str(tmp_path)), settings
            )
    assert first.status == "blocked" and second.meta[SIBLING] == FIRST
    assert cancelled.is_set()
    assert "fresh" not in render_document(second).split("Next step:")[0]


@pytest.mark.parametrize("batch_limit", [0.15, 120.0])
async def test_blocked_batch_page_keeps_its_refusal_at_the_single_read_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    batch_limit: float,
) -> None:
    settings = Settings(http_first={"enabled": False})

    monkeypatch.setattr("hearth.daemon.batch.BATCH_LIMIT_S", batch_limit)

    class SlowCopy(Refusing):
        async def read_copy(self, url, options, deadline, failed):  # type: ignore[no-untyped-def]
            await asyncio.sleep(1)
            return failed

    async with SlowCopy(settings, cache=NullCache(), gate=SchemeGate(), passes=None) as engine:
        started = time.monotonic()
        (result,) = await batch_scrape(
            engine,
            BatchRequest(urls=(FIRST,), cwd=str(tmp_path), options=ScrapeOptions(timeout_s=0.2)),
            settings,
        )
    assert (
        result.status == "blocked" and result.block and result.block.kind == "cloudflare_challenge"
    )
    assert time.monotonic() - started < 0.6


async def test_refusal_during_cache_write_preserves_the_siblings_reading(tmp_path: Path) -> None:
    saving = asyncio.Event()
    refused_first = asyncio.Event()

    class Cache(NullCache):
        async def put(self, url: str, options: ScrapeOptions, document: Document) -> None:
            if url == SECOND:
                saving.set()
                await refused_first.wait()

    class Mixed(Refusing):
        async def render(self, url, options, deadline, **kwargs):  # type: ignore[no-untyped-def]
            if url == FIRST:
                await saving.wait()
                return ScrapeResult(refused(url))
            return ScrapeResult(page(url, text="This address returned its article."))

        async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
            result = await super().scrape(url, options)
            if url == FIRST:
                refused_first.set()
            return result

    settings = Settings(http_first={"enabled": False})
    async with Mixed(settings, cache=Cache(), gate=SchemeGate(), passes=None) as engine:
        async with asyncio.timeout(2):
            first, second = await batch_scrape(
                engine, BatchRequest(urls=(FIRST, SECOND), cwd=str(tmp_path)), settings
            )
    assert first.status == "blocked" and second.ok
    assert "This address returned its article." in second.markdown


async def test_only_batch_row_uses_its_explicit_timeout_before_a_refusal(tmp_path: Path) -> None:
    class Waiting(Refusing):
        async def render(self, url, options, deadline, **kwargs):  # type: ignore[no-untyped-def]
            budget = current_budget.get()
            assert budget
            with budget.queued():
                await asyncio.sleep(0.6)
            return ScrapeResult(refused(url))

    settings = Settings(http_first={"enabled": False})
    options = ScrapeOptions(timeout_s=0.1)
    async with Waiting(settings, cache=NullCache(), gate=SchemeGate(), passes=None) as engine:
        started = time.monotonic()
        (result,) = await batch_scrape(
            engine, BatchRequest(urls=(FIRST,), cwd=str(tmp_path), options=options), settings
        )
    assert result.status == "error" and result.block and result.block.kind == "timeout"
    assert time.monotonic() - started < 0.5
