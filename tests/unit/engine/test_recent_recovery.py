"""A failed public recovery is a short-lived observation about one origin."""

import asyncio
import time
from collections.abc import Callable
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta, tzinfo
from pathlib import Path

import pytest

from hearth.config import RecoverySettings, Settings
from hearth.engine.challenge import controller
from hearth.engine.ladder.signed_in import SignedIn, signed_in_scope
from hearth.engine.result import ScrapeResult
from hearth.engine.router import Engine
from hearth.models import BlockInfo, Document, ScrapeOptions
from hearth.output.render import render_document
from hearth.policy.gate import PolicyGate
from hearth.tools.caller import replying
from tests.unit.test_fallback_policy import public_dns

URL = "https://example-forum.com/blocked"
SIBLING = "https://example-forum.com/open"
REFUSED = "https://example-forum.com/refused"
OTHER = "https://sub.example-forum.com/one"


class Site:
    def __init__(self) -> None:
        self.pages: list[str] = []
        self.recoveries: list[str] = []
        self.readable: set[str] = set()
        self.retry: str | None = None
        self.status = 429
        self.copy = False

    async def page(self, url: str, *args: object) -> ScrapeResult:
        self.pages.append(url)
        doc = Document(
            url=url,
            final_url=url,
            status="blocked",
            block=BlockInfo(
                kind="cloudflare_challenge", evidence="Fixture check", suggestion="Wait."
            ),
            fetched_at=datetime.now(UTC),
        )
        if url in self.readable:
            doc = doc.model_copy(update={"status": "ok", "block": None, "markdown": "Public text"})
            if self.copy:
                doc = doc.model_copy(update={"meta": {"read_instead": "archive"}})
        return ScrapeResult(doc)

    async def recovery(
        self, url: str, *, gate: PolicyGate, **kwargs: object
    ) -> controller.RecoveryRead:
        self.recoveries.append(url)
        await asyncio.sleep(0.01)
        if self.retry is not None:
            gate.record_cooldown(url, self.retry, http_status=self.status)
        return controller.RecoveryRead(
            Document(
                url=url,
                final_url=url,
                status="error",
                tier="browser_recovery",
                http_status=self.status if self.retry is not None else 403,
                meta={"retry_after": self.retry or "", "recovery_main_statuses": "[]"},
                fetched_at=datetime.now(UTC),
            )
        )


@pytest.fixture
def site(monkeypatch: pytest.MonkeyPatch) -> Site:
    source = Site()
    monkeypatch.setattr(controller, "read_with_artifact", source.recovery)
    return source


@pytest.fixture
async def advance(monkeypatch: pytest.MonkeyPatch) -> Callable[[float], None]:
    loop = asyncio.get_running_loop()
    real_time = loop.time
    offset = 0.0
    monkeypatch.setattr(loop, "time", lambda: real_time() + offset)

    class WallClock(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:
            return datetime.now(tz) + timedelta(seconds=offset)

    for module in (
        "hearth.policy.host_pause",
        "hearth.engine.ladder.recent_checks",
        "hearth.output.document.status",
    ):
        monkeypatch.setattr(f"{module}.datetime", WallClock)

    def shift(seconds: float) -> None:
        nonlocal offset
        offset += seconds

    return shift


def reader(monkeypatch: pytest.MonkeyPatch, site: Site) -> Engine:
    settings = Settings(recovery=RecoverySettings(archive=False, open_copy=False))
    gate = PolicyGate(settings, resolver=public_dns, clock=asyncio.get_running_loop().time)
    engine = Engine(settings, gate=gate, passes=None)
    monkeypatch.setattr(engine.public, "read", site.page)
    return engine


@pytest.mark.parametrize(
    ("first", "next_selector"), [("#missing", None), (None, "#ready"), ("#missing", "#ready")]
)
async def test_recovery_receipt_requires_the_same_selector(
    monkeypatch: pytest.MonkeyPatch, site: Site, first: str | None, next_selector: str | None
) -> None:
    async with reader(monkeypatch, site) as engine:
        refused = await engine.scrape(URL, ScrapeOptions(wait_for=first))
        assert refused.status == "blocked" and site.recoveries == [URL]
        assert (await engine.scrape(URL, ScrapeOptions(wait_for=first))).cached
        site.readable.add(URL)
        second = await engine.scrape(URL, ScrapeOptions(wait_for=next_selector))
        assert second.ok and not second.cached
        assert site.pages == [URL, URL]


@pytest.mark.parametrize("retry", [None, "0"], ids=["challenge", "rate-limit"])
async def test_repeat_reports_first_failure_and_its_age_until_expiry(
    monkeypatch: pytest.MonkeyPatch, site: Site, advance: Callable[[float], None], retry: str | None
) -> None:
    site.retry = retry
    async with reader(monkeypatch, site) as engine:
        first = await engine.scrape(URL)
        assert first.block and first.status == "blocked" and not first.cached
        advance(180)
        started = time.perf_counter()
        again = await engine.scrape(URL)
        assert time.perf_counter() - started < 1
        assert site.recoveries == [URL]
        with replying("cli", "scrape"):
            text = render_document(again)
        assert first.block.evidence in text
        assert again.block and first.block.suggestion in again.block.suggestion
        assert "recovery failed 3 min ago" in text.lower() and "--fresh" in text
        if retry:
            assert "Retry-After: 0" in text
        sibling = await engine.scrape(REFUSED)
        assert not sibling.cached and sibling.diagnostics.attempts == 1 and sibling.url == REFUSED
        assert sibling.block and sibling.block.kind == "cloudflare_challenge"
        text = render_document(sibling)
        assert "Fixture check" in text and "Recovery failed 3 min ago on another address" in text
        assert site.pages == [URL, REFUSED] and site.recoveries == [URL]
        await engine.scrape(OTHER)
        assert site.pages == [URL, REFUSED, OTHER] and site.recoveries == [URL, OTHER]
        advance(420)
        await engine.scrape(URL)
        assert site.pages == [URL, REFUSED, OTHER, URL] and site.recoveries == [URL, OTHER, URL]


async def test_an_origin_success_clears_the_failure_and_fresh_reaches_the_site(
    monkeypatch: pytest.MonkeyPatch, site: Site, advance: Callable[[float], None]
) -> None:
    site.readable.add(SIBLING)
    async with reader(monkeypatch, site) as engine:
        assert (await engine.scrape(URL)).status == "blocked"
        advance(60)
        assert (await engine.scrape(URL)).cached
        assert site.pages == site.recoveries == [URL]
        assert (await engine.scrape(SIBLING)).ok
        assert site.pages == [URL, SIBLING] and site.recoveries == [URL]
        await engine.scrape(URL)
        assert site.recoveries == [URL, URL]
        # A readable cached page is more informative than another address's refusal.
        assert (await engine.scrape(SIBLING)).ok
        await engine.scrape(URL, ScrapeOptions(fresh=True))
        assert site.recoveries == [URL, URL, URL]
        assert site.pages == [URL, SIBLING, URL, URL]
        await engine.scrape(REFUSED, ScrapeOptions(fresh=True))
        assert site.pages[-1] == site.recoveries[-1] == REFUSED
        pages = list(site.pages)
        assert (await engine.scrape(URL)).cached and (await engine.scrape(REFUSED)).cached
        assert site.pages == pages


@pytest.mark.parametrize("status", [429, 503], ids=["whole-host", "redirect-address"])
async def test_a_sibling_can_issue_a_new_pause(
    monkeypatch: pytest.MonkeyPatch, site: Site, advance: Callable[[float], None], status: int
) -> None:
    async with reader(monkeypatch, site) as engine:
        await engine.scrape(URL)
        advance(60)
        observed = datetime.now(UTC) + timedelta(minutes=1)
        final_url = REFUSED if status == 429 else REFUSED + "/final"

        async def limited(url: str, *args: object) -> ScrapeResult:
            site.pages.append(url)
            engine.gate.record_cooldown(final_url, "900", http_status=status)
            return ScrapeResult(
                Document(
                    url=url,
                    final_url=final_url,
                    status="blocked",
                    http_status=status,
                    fetched_at=observed,
                    block=BlockInfo(
                        kind="rate_limited", evidence="Quota reached.", suggestion="Wait."
                    ),
                    meta={"retry_after": "900"},
                )
            )

        monkeypatch.setattr(engine.public, "read", limited)
        live = await engine.scrape(REFUSED)
        assert not live.cached and live.http_status == status and live.fetched_at == observed
        assert live.meta["host_pause_host"] == "example-forum.com"
        if status == 503:
            assert live.meta["host_pause_address"] == final_url
        assert "Quota reached." in render_document(live)
        assert "Recovery failed 1 min ago on another address" in render_document(live)
        assert "in 900 s" in render_document(live)
        advance(60)
        assert "in 840 s" in render_document(live) and "failed 2 min ago" in render_document(live)
        held = await engine.scrape(
            SIBLING if status == 429 else final_url, ScrapeOptions(fresh=True)
        )
        assert held.cached and held.block and "unlock" not in held.block.suggestion
        assert site.pages == [URL, REFUSED] and site.recoveries == [URL]
        advance(840)
        assert "reported pause has ended" in render_document(live)


async def test_a_live_retry_after_outlasts_the_window_even_for_a_fresh_read(
    monkeypatch: pytest.MonkeyPatch, site: Site, advance: Callable[[float], None]
) -> None:
    site.retry = "900"
    async with reader(monkeypatch, site) as engine:
        await engine.scrape(URL)
        advance(660)
        limited = await engine.scrape(URL, ScrapeOptions(fresh=True))
        assert (await engine.scrape(SIBLING, ScrapeOptions(fresh=True))).cached
        assert site.pages == site.recoveries == [URL]
        reply = render_document(limited)
        assert "recovery failed 11 min ago" in reply.lower() and "UTC" in reply
        assert "after the pause" in reply.lower() and "fresh=true" in reply
        assert "Retry-After: 900" not in reply and "in 240 s" in reply
        assert limited.meta["host_pause_host"] == "example-forum.com"
        advance(60)
        redisplayed = render_document(limited)
        assert "in 180 s" in redisplayed and "Recovery failed 12 min ago" in redisplayed
        advance(180)
        expired = render_document(limited)
        assert "reported pause has ended" in expired and "Recovery failed 15 min ago" in expired
        assert "fresh=true" in expired and "After the pause" not in expired
        await engine.scrape(URL, ScrapeOptions(fresh=True))
        assert site.pages == site.recoveries == [URL, URL]


async def test_first_repeat_after_a_short_pause_can_retry_now(
    monkeypatch: pytest.MonkeyPatch, site: Site, advance: Callable[[float], None]
) -> None:
    site.retry = "3"
    async with reader(monkeypatch, site) as engine:
        await engine.scrape(URL)
        advance(10)
        with replying("cli", "scrape"):
            reply = render_document(await engine.scrape(URL))
        assert "reported pause has ended" in reply and "Recovery failed 10 s ago" in reply
        assert "Wait for the reported Retry-After" not in reply and "--fresh" in reply
        assert site.recoveries == [URL]
        await engine.scrape(URL, ScrapeOptions(fresh=True))
        assert site.recoveries == [URL, URL]


async def test_an_address_pause_does_not_forbid_a_fresh_sibling(
    monkeypatch: pytest.MonkeyPatch, site: Site
) -> None:
    site.retry, site.status = "900", 503
    site.readable.add(SIBLING)
    async with reader(monkeypatch, site) as engine:
        await engine.scrape(URL)
        assert (await engine.scrape(SIBLING, ScrapeOptions(fresh=True))).ok
        assert site.pages == [URL, SIBLING]


@pytest.mark.parametrize("changed", ["paid", "connected", "recovery-off"])
async def test_a_different_reader_can_answer_the_sibling(
    monkeypatch: pytest.MonkeyPatch, site: Site, changed: str
) -> None:
    async def connected(
        url: str, options: ScrapeOptions, public: Document, deadline: float
    ) -> SignedIn | None:
        assert public.ok
        return None

    site.readable.add(SIBLING)
    options = ScrapeOptions(fallback=changed == "paid", browser_recovery=changed != "recovery-off")
    async with reader(monkeypatch, site) as engine:
        await engine.scrape(URL)
        with signed_in_scope(connected) if changed == "connected" else nullcontext():
            assert (await engine.scrape(SIBLING, options)).ok
    assert site.pages == [URL, SIBLING] and site.recoveries == [URL]


async def test_a_copy_does_not_clear_the_origin_and_a_denial_still_wins(
    monkeypatch: pytest.MonkeyPatch, site: Site, tmp_path: Path
) -> None:
    site.readable.add(SIBLING)
    site.copy = True
    async with reader(monkeypatch, site) as engine:
        await engine.scrape(URL)
        assert (await engine.scrape(SIBLING, ScrapeOptions(fresh=True))).ok
        assert (await engine.scrape(URL)).cached
        (tmp_path / "machine-policy.toml").write_text(
            '[[policy]]\nhost="example-forum.com"\ndeny=true\n', encoding="utf-8"
        )
        denied = await engine.scrape(URL)
    assert denied.block and denied.block.kind == "policy_refused"
    assert site.recoveries == [URL]


async def test_a_new_daemon_can_still_use_an_existing_cached_challenge(
    monkeypatch: pytest.MonkeyPatch, site: Site
) -> None:
    async with reader(monkeypatch, site) as engine:
        await engine.scrape(URL)
    async with reader(monkeypatch, site) as restarted:
        answer = await restarted.scrape(URL)
    assert answer.cached and answer.block and answer.block.kind == "cloudflare_challenge"
    assert site.pages == site.recoveries == [URL]


async def test_interleaved_reader_configurations_each_remember_their_failure(
    monkeypatch: pytest.MonkeyPatch, site: Site
) -> None:
    site.retry = "0"
    async with reader(monkeypatch, site) as engine:
        for index, fallback in enumerate([False, True, False, True]):
            blocked = await engine.scrape(URL, ScrapeOptions(fallback=fallback))
            assert blocked.cached == (index >= 2)
        assert site.recoveries == [URL, URL]
        site.readable.add(SIBLING)
        assert (await engine.scrape(SIBLING, ScrapeOptions(fresh=True))).ok
        for fallback in (False, True):
            assert not (await engine.scrape(URL, ScrapeOptions(fallback=fallback))).cached
        assert site.recoveries == [URL] * 4
