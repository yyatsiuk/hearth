"""Paid recovery is opt-in and cannot cross policy or cache boundaries."""

import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hearth.cache.store import SQLiteCache
from hearth.config import Settings
from hearth.engine.result import ScrapeResult
from hearth.models import BlockInfo, Document, ScrapeOptions
from hearth.policy.gate import PolicyGate
from tests.support.public_ladder import ScriptedPublicEngine
from tests.unit.test_fallback_policy import public_dns


class Provider:
    markdown = "# Recovered public content"

    def __init__(self) -> None:
        self.calls = 0

    async def recover(
        self,
        document: Document,
        *,
        timeout_s: float = 30,
        admit: Callable[[], Awaitable[bool]] | None = None,
    ) -> Document:
        assert admit is not None and await admit()
        self.calls += 1
        return document.model_copy(
            update={
                "status": "ok",
                "tier": "fallback",
                "block": None,
                "markdown": self.markdown,
                "meta": {"provider": "firecrawl", "credits_used": "1"},
            }
        )

    async def close(self) -> None:
        pass


class Reader(ScriptedPublicEngine):
    status = "blocked"
    final = "https://example-forum.com/article"
    reads = 0

    async def read_public(
        self, url: str, options: ScrapeOptions, deadline: float, retry_on_block: bool
    ) -> ScrapeResult:
        self.reads += 1
        return ScrapeResult(
            Document.model_validate(
                {
                    "url": url,
                    "final_url": self.final,
                    "status": self.status,
                    "fetched_at": datetime.now(UTC),
                    "block": BlockInfo(kind="http_403", evidence="Blocked", suggestion="Stop"),
                }
            )
        )


@pytest.mark.parametrize(
    "status", ["blocked", "login_wall", "consent_wall", "not_found", "error", "unsupported", "ok"]
)
async def test_only_blocked_can_trigger_recovery(tmp_path: Path, status: str) -> None:
    settings = Settings(fallback={"firecrawl": {"enabled": True}})
    provider = Provider()
    async with Reader(
        settings,
        gate=PolicyGate(settings, resolver=public_dns),
        cache=SQLiteCache(tmp_path / "cache.db"),
        fallback=provider,
    ) as engine:
        engine.status = status
        result = await engine.scrape("https://example-forum.com/article")
    assert provider.calls == (1 if status == "blocked" else 0)
    assert result.tier == ("fallback" if status == "blocked" else "browser")


@pytest.mark.parametrize(
    "configured, override, calls", [(False, None, 0), (False, True, 1), (True, False, 0)]
)
async def test_per_call_fallback_overrides_default(
    tmp_path: Path, configured: bool, override: bool | None, calls: int
) -> None:
    settings = Settings(fallback={"firecrawl": {"enabled": configured}})
    provider = Provider()
    async with Reader(
        settings, gate=PolicyGate(settings, resolver=public_dns), fallback=provider
    ) as engine:
        await engine.scrape("https://example-forum.com/article", ScrapeOptions(fallback=override))
    assert provider.calls == calls


async def test_fallback_cache_is_separate_and_revalidates_final_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "config.toml"
    config.write_text("[fallback.firecrawl]\nenabled=true\n", encoding="utf-8")
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    settings, provider = Settings(), Provider()
    async with Reader(
        settings, gate=PolicyGate(settings, resolver=public_dns), fallback=provider
    ) as engine:
        engine.final = "https://sub.example-forum.com/article"
        first = await engine.scrape("https://example-forum.com/article")
        assert first.tier == "fallback" and provider.calls == 1
        cached = await engine.scrape("https://example-forum.com/article")
        assert cached.cached and provider.calls == 1
        assert cached.tier == "fallback"
        ordinary = await engine.scrape(
            "https://example-forum.com/article", ScrapeOptions(fallback=False)
        )
        assert ordinary.status == "blocked" and not ordinary.cached
        config.write_text(
            "[fallback.firecrawl]\nenabled=true\n[[policy]]\n"
            'host="sub.example-forum.com"\nfallback=false\n',
            encoding="utf-8",
        )
        denied = await engine.scrape("https://example-forum.com/article")
        assert denied.status == "blocked" and not denied.cached and provider.calls == 1
        config.write_text("[fallback.firecrawl]\nenabled=false\n", encoding="utf-8")
        disabled = await engine.scrape(
            "https://example-forum.com/article", ScrapeOptions(fresh=True)
        )
        assert disabled.status == "blocked" and provider.calls == 1


@pytest.mark.parametrize(
    "replacement, override, allowed",
    [
        ("enabled=false", None, False),
        ("enabled=false", True, True),
        ('enabled=true\ncredentials="env:CHANGED_PROVIDER_KEY"', True, False),
    ],
)
async def test_queued_recovery_rechecks_config_without_overriding_explicit_opt_in(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    replacement: str,
    override: bool | None,
    allowed: bool,
) -> None:
    config = tmp_path / "config.toml"
    config.write_text("[fallback.firecrawl]\nenabled=true\n", encoding="utf-8")
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    verdicts: list[bool] = []

    class QueuedProvider(Provider):
        async def recover(
            self,
            document: Document,
            *,
            timeout_s: float = 30,
            admit: Callable[[], Awaitable[bool]] | None = None,
        ) -> Document:
            config.write_text("[fallback.firecrawl]\n" + replacement + "\n", encoding="utf-8")
            assert admit is not None
            verdicts.append(await admit())
            return document

    settings = Settings()
    async with Reader(
        settings, gate=PolicyGate(settings, resolver=public_dns), fallback=QueuedProvider()
    ) as engine:
        await engine.scrape("https://example-forum.com/article", ScrapeOptions(fallback=override))
    assert verdicts == [allowed]


async def test_no_paid_call_starts_without_time_to_finish(tmp_path: Path) -> None:
    # A call cut off by the request deadline costs a credit and returns nothing.
    settings = Settings(fallback={"firecrawl": {"enabled": True}})
    provider = Provider()
    async with Reader(
        settings,
        gate=PolicyGate(settings, resolver=public_dns),
        cache=SQLiteCache(tmp_path / "cache.db"),
        fallback=provider,
    ) as engine:
        result = await engine.scrape(
            "https://example-forum.com/article", ScrapeOptions(timeout_s=10)
        )
    assert provider.calls == 0 and result.status == "blocked"
    assert "fallback_skipped_deadline" in result.diagnostics.warnings


@pytest.mark.parametrize(
    "kind, http_status, retry_after",
    [("rate_limited", 403, ""), ("http_429", 403, ""), (None, 429, ""), (None, 403, "60")],
)
async def test_rate_limit_is_terminal_even_when_paid_recovery_enabled(
    kind: str | None, http_status: int, retry_after: str
) -> None:
    settings = Settings(fallback={"firecrawl": {"enabled": True}})
    provider = Provider()
    async with Reader(
        settings, gate=PolicyGate(settings, resolver=public_dns), fallback=provider
    ) as engine:
        doc = Document(
            url=Reader.final,
            final_url=Reader.final,
            status="blocked",
            fetched_at=datetime.now(UTC),
            http_status=http_status,
            block=BlockInfo(kind=kind, evidence="limited", suggestion="Wait") if kind else None,
            meta={"retry_after": retry_after} if retry_after else {},
        )
        options = await engine._fallback.options(Reader.final, ScrapeOptions())
        result = await engine._fallback.recover(doc, options, time.monotonic() + 75)
    assert provider.calls == 0
    assert result == doc


async def test_shopping_copy_marks_prices_on_first_read_and_cache_hit(tmp_path: Path) -> None:
    url = "https://example-forum.com/products/lamp"
    settings = Settings(fallback={"firecrawl": {"enabled": True}})
    provider = Provider()
    provider.markdown = "Ships toTest City, 00000\n\nPickup today. $12.50"
    async with Reader(
        settings,
        gate=PolicyGate(settings, resolver=public_dns),
        fallback=provider,
        cache=SQLiteCache(tmp_path / "cache.db"),
    ) as engine:
        engine.final = url
        first, hit = await engine.scrape(url), await engine.scrape(url)
    assert first.ok and hit.cached and provider.calls == 1
    assert first.markdown == hit.markdown
    assert first.markdown.startswith("Prices, stock, pickup and delivery below are for Firecrawl")
    assert "Page location: Ships toTest City, 00000" in first.markdown.splitlines()[0]
