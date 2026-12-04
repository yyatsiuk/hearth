"""Cached readings and failures apply only to the request that produced them."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from hearth.cache.store import SQLiteCache, document_key
from hearth.changes.models import Target
from hearth.config import Settings, hearth_home
from hearth.egress.context import route_scope
from hearth.engine import Engine
from hearth.engine.direct.client import DirectClient
from hearth.engine.result import ScrapeResult
from hearth.models import BlockInfo, Diagnostics, Document, ScrapeOptions
from hearth.policy.gate import PolicyGate
from tests.support.engine_defaults import NullCache, SchemeGate
from tests.unit.engine.test_changes_sources import RELEASES, SINCE, Api, _engine, _json, _pypi_api
from tests.unit.engine.test_http_first_router import HOST, ON, browser_document, trust
from tests.unit.engine.test_recent_failures import URL, Slow, failed
from tests.unit.test_fallback_policy import public_dns
from tests.unit.test_fallback_router import Provider, Reader


async def test_selector_reads_use_their_own_document(tmp_path: Path) -> None:
    cache = SQLiteCache(tmp_path / "cache.db")
    plain, waited = ScrapeOptions(), ScrapeOptions(wait_for="#ready")
    doc = browser_document(HOST)
    try:
        await cache.put(HOST, plain, doc)
        assert await cache.get(HOST, waited) is None
        await cache.put(HOST, waited, doc.model_copy(update={"markdown": "Widget loaded"}))
        hit = await cache.get(HOST, waited)
        assert hit is not None and hit.markdown == "Widget loaded"
        ordinary = await cache.get(HOST, plain)
        assert ordinary is not None and ordinary.markdown == doc.markdown
        assert await cache.get(HOST, ScrapeOptions(wait_for="#other")) is None
        assert document_key(HOST, ScrapeOptions(wait_for="browser_http")) != document_key(
            HOST, ScrapeOptions(browser_http=True)
        )
    finally:
        await cache.close()


@pytest.mark.parametrize("source", ["http_first", "http_rescue"])
async def test_plain_http_read_cannot_satisfy_a_selector(source: str) -> None:
    rendered = browser_document(HOST)
    plain = rendered.model_copy(update={"meta": {"html_source": source}})
    async with Engine(ON, gate=SchemeGate(), passes=None) as engine:
        await trust(engine)
        assert await engine.http_first.can_reuse(plain, ScrapeOptions())
        waited = ScrapeOptions(wait_for=".ready")
        assert not await engine.http_first.can_reuse(plain, waited)
        assert await engine.http_first.can_reuse(rendered, waited)


@pytest.mark.parametrize(
    ("other_partition", "other_selector"), [("a", None), ("b", "#lazy")], ids=["selector", "route"]
)
async def test_remembered_timeout_requires_the_same_selector_and_route(
    monkeypatch: pytest.MonkeyPatch,
    other_partition: str,
    other_selector: str | None,
) -> None:
    partition = ["a"]
    monkeypatch.setattr("hearth.engine.router.route_partition", lambda gate: partition[0])
    selector = ScrapeOptions(wait_for="#lazy")
    async with Slow(Settings(), cache=NullCache(), gate=SchemeGate(), passes=None) as engine:
        first = await engine.scrape(URL, selector)
        assert first.block and first.block.kind == "timeout"
        assert (await engine.scrape(URL, selector)).cached
        partition[0] = other_partition
        other_options = ScrapeOptions(wait_for=other_selector)
        assert not (await engine.scrape(URL, other_options)).cached
        assert (await engine.scrape(URL, other_options)).cached
        partition[0] = "a"
        assert (await engine.scrape(URL, selector)).cached
        assert engine.reads == 2


async def test_changes_reads_are_reused_only_in_the_same_partition() -> None:
    api = _pypi_api()
    target = Target(ecosystem="pypi", name="demo-lib")
    async with await _engine(api) as engine:
        for partition, expected in (("a", False), ("a", True), ("b", False), ("a", True)):
            with route_scope("direct", partition):
                report = await engine.changes(target, SINCE)
                assert report.error is None and report.cached == expected
    assert api.requests[RELEASES] == 2


@pytest.mark.parametrize(
    ("config_text", "admitted"),
    [
        ('[egress.relay]\nproxy="http://127.0.0.1:3128"\n', True),
        ('[[policy]]\nhost="example-forum.com"\ndeny=true\n', False),
        ("invalid table = [", False),
    ],
    ids=["route", "deny", "invalid"],
)
async def test_changes_reloads_file_policy_before_reusing_a_report(
    monkeypatch: pytest.MonkeyPatch,
    config_text: str,
    admitted: bool,
) -> None:
    source = "https://example-forum.com/releases"
    monkeypatch.setattr("hearth.engine.changes.read.npm_url", lambda package: source)
    body = (
        b'{"versions":{"1.0.0":{}},"time":{"1.0.0":"2026-01-10T10:00:00Z"},'
        b'"dist-tags":{"latest":"1.0.0"}}'
    )
    api = Api({source: _json(body)})
    target = Target(ecosystem="npm", name="demo-lib")
    settings = Settings(
        policy_defaults={
            "allow_private_hosts": True,
            "default_min_interval_s": 0,
            "default_jitter_s": 0,
        }
    )
    gate = PolicyGate(settings, resolver=public_dns)
    async with Engine(settings, gate=gate, cache=NullCache()) as engine:
        await engine.direct.close()
        engine.direct = DirectClient(gate, transport=api.transport())
        first = await engine.changes(target, SINCE, changelogs=False)
        assert first.releases and not first.cached
        assert (await engine.changes(target, SINCE, changelogs=False)).cached
        # The daemon's standalone changes call has no enclosing page admission.
        (hearth_home() / "config.toml").write_text(config_text)
        updated = await engine.changes(target, SINCE, changelogs=False)
        assert not updated.cached
        if admitted:
            assert updated.releases == first.releases
            assert (await engine.changes(target, SINCE, changelogs=False)).cached
        else:
            assert updated.error and not updated.releases
    assert api.requests[source] == (2 if admitted else 1)


@pytest.mark.parametrize(
    "warning", ["browser_recovery_skipped_deadline", "fallback_skipped_deadline"]
)
async def test_deadline_limited_block_is_not_stored(tmp_path: Path, warning: str) -> None:
    cache = SQLiteCache(tmp_path / "cache.db")
    options = ScrapeOptions(fallback=True, browser_recovery=True)
    blocked = Document(
        url=HOST,
        final_url=HOST,
        fetched_at=datetime.now(UTC),
        status="blocked",
        diagnostics=Diagnostics(warnings=(warning,)),
    )
    try:
        await cache.put(HOST, options, blocked)
        assert await cache.get(HOST, options) is None
        await cache.put(HOST, options, blocked.model_copy(update={"diagnostics": Diagnostics()}))
        assert await cache.get(HOST, options) is not None
    finally:
        await cache.close()


@pytest.mark.parametrize(
    "warning", ["browser_recovery_skipped_deadline", "fallback_skipped_deadline", None]
)
async def test_cached_deadline_limited_block_is_not_a_final_answer(
    tmp_path: Path, warning: str | None
) -> None:
    cache = SQLiteCache(tmp_path / "cache.db")
    url = Reader.final
    options = ScrapeOptions(browser_recovery=True, fallback=True, browser_http=False)
    blocked = Document(
        url=url,
        final_url=url,
        fetched_at=datetime.now(UTC),
        status="blocked",
        block=BlockInfo(kind="http_403", evidence="Legacy block", suggestion="Stop"),
        diagnostics=Diagnostics(warnings=(warning,) if warning else ()),
    )
    # Older writers persisted unfinished blocks under the same key as finished reads.
    cache._write(
        "documents",
        document_key(url, options),
        blocked.model_dump_json(),
        blocked.fetched_at.timestamp(),
        600,
    )
    hit = await cache.get(url, options)
    assert hit and hit.cached and hit.diagnostics == blocked.diagnostics
    settings = Settings()
    async with Reader(
        settings, gate=PolicyGate(settings, resolver=public_dns), cache=cache, fallback=Provider()
    ) as engine:
        engine.status = "ok"
        result = await engine.scrape(url, options)
        if warning:
            assert result.ok and not result.cached and engine.reads == 1
        else:
            assert result.cached and result.block == blocked.block and engine.reads == 0


async def test_unfinished_final_tier_is_not_remembered_as_a_completed_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def no_copy(
        self: Engine,
        url: str,
        options: ScrapeOptions,
        deadline: float,
        result: ScrapeResult,
        retry_on_block: bool,
    ) -> ScrapeResult:
        # Only the earlier tier finished. The final tier will decide whether time remains.
        diagnostics = Diagnostics(warnings=("browser_recovery_failed",))
        return ScrapeResult(result.document.model_copy(update={"diagnostics": diagnostics}))

    monkeypatch.setattr(Reader, "_after_public", no_copy)
    settings = Settings()
    provider = Provider()
    async with Reader(
        settings,
        gate=PolicyGate(settings, resolver=public_dns),
        fallback=provider,
        cache=NullCache(),
    ) as engine:
        options = ScrapeOptions(browser_recovery=True, fallback=True)
        first = await engine.scrape(engine.final, options.model_copy(update={"timeout_s": 5}))
        assert "fallback_skipped_deadline" in first.diagnostics.warnings
        second = await engine.scrape(engine.final, options)
        assert second.ok and provider.calls == 1


async def test_deadline_limited_connection_reset_is_not_a_recent_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def reset(
        self: Engine, url: str, options: ScrapeOptions, deadline: float, retry_on_block: bool
    ) -> ScrapeResult:
        return ScrapeResult(failed("connection_reset", "blocked"))

    monkeypatch.setattr(Reader, "_ladder", reset)
    settings = Settings()
    provider = Provider()
    async with Reader(
        settings,
        gate=PolicyGate(settings, resolver=public_dns),
        fallback=provider,
        cache=NullCache(),
    ) as engine:
        # Equal short limits expose a wrongly remembered failure independently of
        # the existing exemption for a request with a larger budget.
        options = ScrapeOptions(browser_recovery=False, fallback=True, timeout_s=5)
        first = await engine.scrape(URL, options)
        assert first.block and first.block.kind == "connection_reset"
        assert "fallback_skipped_deadline" in first.diagnostics.warnings
        second = await engine.scrape(URL, options)
        assert not second.cached and provider.calls == 0
