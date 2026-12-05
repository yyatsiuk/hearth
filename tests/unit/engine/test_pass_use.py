"""Passes in the reader: carried into a context, refreshed, dropped when stale, never in evals."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from playwright.async_api import BrowserContext

from hearth.cache.store import SQLiteCache
from hearth.engine import Engine
from hearth.engine.browser.pass_use import PassUse
from hearth.engine.browser.passes import PassStore, StoredCookie
from hearth.engine.detect.checks import with_unlock_hint
from hearth.engine.result import ScrapeResult
from hearth.evalkit import runner
from hearth.models import BlockInfo, Document, ScrapeOptions, Status
from hearth.ports import Admission
from hearth.request_context import request_scope
from tests.support.engine_defaults import SchemeGate

URL = "https://www.example.com/article"
SECRET = "clearance-secret"
_SAME_SITE = {"Strict", "Lax", "None"}


class FakeContext:
    """Validates cookies the way Playwright's add_cookies does before Chrome sees them."""

    def __init__(self, after: list[dict[str, Any]] | None = None) -> None:
        self.added: list[dict[str, Any]] = []
        self.after = after

    async def add_cookies(self, cookies: list[dict[str, Any]]) -> None:
        for cookie in cookies:
            assert isinstance(cookie["name"], str) and isinstance(cookie["value"], str)
            assert ("url" in cookie) != ("domain" in cookie and "path" in cookie)
            assert cookie["expires"] == -1 or cookie["expires"] > 0
            assert cookie["sameSite"] in _SAME_SITE
            assert set(cookie) <= {
                "name", "value", "url", "domain", "path", "expires",
                "httpOnly", "secure", "sameSite", "partitionKey", "_crHasCrossSiteAncestor",
            }  # fmt: skip
        self.added.extend(cookies)

    async def cookies(self) -> list[dict[str, Any]]:
        return self.after if self.after is not None else self.added


def context(fake: FakeContext) -> BrowserContext:
    return cast(BrowserContext, fake)


def clearance(value: str = SECRET, expires: float | None = None) -> StoredCookie:
    stamp = expires or (datetime.now(UTC) + timedelta(minutes=30)).timestamp()
    return StoredCookie("cf_clearance", value, ".example.com", expires=stamp, secure=True)


def doc(status: Status, kind: str | None = None, fetched: datetime | None = None) -> Document:
    return Document(
        url=URL,
        final_url=URL,
        status=status,
        markdown="Content" if status == "ok" else "",
        fetched_at=fetched or datetime.now(UTC),
        block=BlockInfo(kind=kind, evidence="cf-mitigated: challenge", suggestion="Human.")
        if kind
        else None,
    )


@pytest.fixture
def store(tmp_path: Path) -> PassStore:
    return PassStore(tmp_path / "passes.json")


async def test_apply_adds_only_matching_passes(store: PassStore) -> None:
    store.save("www.example.com", [], [clearance()])
    store.save("other.org", [], [StoredCookie("datadome", "x", ".other.org", expires=4e9)])
    fake = FakeContext()
    used = await PassUse(store).apply(context(fake), URL)
    assert [p.site for p in used] == ["www.example.com"]
    assert [(c["name"], c["value"]) for c in fake.added] == [("cf_clearance", SECRET)]


async def test_an_ok_read_refreshes_and_a_returning_check_removes_the_pass(
    store: PassStore,
) -> None:
    store.save("www.example.com", [], [clearance()])
    fake = FakeContext()
    use = PassUse(store)
    used = await use.apply(context(fake), URL)
    rotated, read = [clearance("rotated").to_browser()], doc("ok")
    assert await use.settle(context(FakeContext(rotated)), used, URL, read) == read
    (refreshed,) = store.list()
    assert refreshed.cookies[0].value == "rotated" and refreshed.last_used is not None

    used = await use.apply(context(FakeContext()), URL)
    stale = await use.settle(context(fake), used, URL, doc("blocked", "cloudflare_challenge"))
    assert store.list() == ()
    stale = with_unlock_hint(stale, URL)
    assert stale.block is not None
    assert "pass for www.example.com expired" in stale.block.suggestion
    assert f"hearth unlock {URL}" in stale.block.suggestion


async def test_a_check_on_a_host_the_cookies_never_reached_keeps_the_pass(
    store: PassStore,
) -> None:
    # The pass applies to the parent host (it may redirect to www), but a host-only cookie
    # of www is never sent to the parent: a check met there says nothing about the pass.
    parent = "https://example.com/article"
    host_only = StoredCookie("cf_clearance", SECRET, "www.example.com", expires=4e9, secure=True)
    store.save("www.example.com", [], [host_only])
    use = PassUse(store)
    used = await use.apply(context(FakeContext()), parent)
    assert [p.site for p in used] == ["www.example.com"]
    checked = doc("blocked", "cloudflare_challenge").model_copy(
        update={"url": parent, "final_url": parent}
    )
    assert await use.settle(context(FakeContext()), used, parent, checked) == checked
    assert len(store.list()) == 1


async def test_a_rate_limit_says_nothing_about_the_pass(store: PassStore) -> None:
    store.save("www.example.com", [], [clearance()])
    use = PassUse(store)
    used = await use.apply(context(FakeContext()), URL)
    limited = doc("blocked", "rate_limited")
    assert await use.settle(context(FakeContext()), used, URL, limited) == limited
    assert len(store.list()) == 1


async def test_evals_never_read_or_write_passes(store: PassStore) -> None:
    store.save("www.example.com", [], [clearance()])
    use, fake = PassUse(store), FakeContext()
    with request_scope("eval"):
        assert await use.apply(context(fake), URL) == ()
        assert not await use.newer_than(URL, datetime(2000, 1, 1, tzinfo=UTC))
    assert fake.added == []


async def test_the_eval_runner_builds_its_engine_without_passes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: list[dict[str, object]] = []

    class Recorder:
        def __init__(self, *args: object, **kwargs: object) -> None:
            seen.append(kwargs)

        async def __aenter__(self) -> "Recorder":
            return self

        async def __aexit__(self, *exc: object) -> None:
            return None

    monkeypatch.setattr(runner, "Engine", Recorder)
    await runner.capture_cases((), tmp_path)
    await runner.run_cases((), offline=True, label="t", root=tmp_path)
    assert seen == [{"passes": None}, {"passes": None}]


class PolicyGate(SchemeGate):
    def __init__(self, retry_on_block: bool) -> None:
        self.retry_on_block = retry_on_block

    async def allows(self, url: str) -> Admission:
        admission = await super().allows(url)
        return admission.model_copy(update={"retry_on_block": self.retry_on_block})

    @asynccontextmanager
    async def slot(self, url: str) -> AsyncIterator[Admission]:
        yield await self.allows(url)


async def _engine_reading(
    tmp_path: Path, store: PassStore, cached: Document, *, retry_on_block: bool = True
) -> tuple[Engine, list[str]]:
    cache = SQLiteCache(tmp_path / "cache.db")
    # Where an earlier ordinary read stored it: browser recovery is on by default.
    await cache.put(URL, ScrapeOptions(browser_recovery=True), cached)
    # The hint is for macOS hosts; this test runs anywhere.
    engine = Engine(
        gate=PolicyGate(retry_on_block), cache=cache, passes=store, unlock_available=True
    )
    calls: list[str] = []

    async def ladder(url: str, *args: object) -> ScrapeResult:
        calls.append(url)
        return ScrapeResult(doc("ok"))

    engine.public.read = ladder  # type: ignore[method-assign]
    return engine, calls


async def test_a_block_cached_before_a_pass_is_read_again(tmp_path: Path, store: PassStore) -> None:
    blocked = doc("blocked", "cloudflare_challenge", datetime.now(UTC) - timedelta(minutes=2))
    engine, calls = await _engine_reading(tmp_path, store, blocked)
    async with engine:
        first = await engine.scrape(URL)
        assert first.cached and first.status == "blocked" and calls == []
        assert first.block is not None and "hearth unlock" in first.block.suggestion
        store.save("www.example.com", [], [clearance()])
        second = await engine.scrape(URL)
    assert second.status == "ok" and not second.cached and calls == [URL]


async def test_policy_that_forbids_retries_gets_no_unlock_hint(
    tmp_path: Path, store: PassStore
) -> None:
    blocked = doc("blocked", "cloudflare_challenge")
    engine, _ = await _engine_reading(tmp_path, store, blocked, retry_on_block=False)
    async with engine:
        result = await engine.scrape(URL)
    assert result.block is not None and result.block.suggestion == "Human."


async def test_the_cache_never_holds_a_cookie_value(tmp_path: Path, store: PassStore) -> None:
    store.save("www.example.com", [], [clearance()])
    engine, _ = await _engine_reading(tmp_path, store, doc("blocked", "datadome"))
    async with engine:
        await engine.scrape(URL)
    assert SECRET.encode() not in (tmp_path / "cache.db").read_bytes()
