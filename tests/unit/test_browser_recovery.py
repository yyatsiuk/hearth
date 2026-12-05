"""Normal engine routing must recover a bot wall without changing other failures."""

import asyncio
import time
from datetime import UTC, datetime

import pytest

from hearth.cache.store import document_key
from hearth.config import Settings
from hearth.engine.challenge import controller
from hearth.engine.result import ScrapeResult
from hearth.engine.router import Engine
from hearth.engine.snapshot.page import Node, PageSnapshot
from hearth.models import BlockInfo, Document, ScrapeOptions
from hearth.policy.gate import PolicyGate
from tests.support.public_ladder import ScriptedPublicEngine
from tests.support.shop_page import reading
from tests.unit.test_fallback_policy import public_dns

URL = "https://example-forum.com/article"


class Reader(ScriptedPublicEngine):
    calls = 0

    async def read_public(self, url, options, deadline, retry_on_block):
        return ScrapeResult(
            Document(
                url=url,
                final_url=url,
                status="blocked",
                fetched_at=datetime.now(UTC),
                block=BlockInfo(
                    kind="cloudflare_challenge", evidence="challenge", suggestion="Open browser"
                ),
            )
        )

    async def recover_page(self, result, options, deadline):
        self.calls += 1
        return ScrapeResult(
            result.document.model_copy(
                update={
                    "status": "ok",
                    "markdown": "# Requested article",
                    "block": None,
                    "tier": "browser_recovery",
                }
            )
        )


async def test_normal_scrape_invokes_browser_recovery(monkeypatch):
    settings = Settings()
    async with Reader(settings, gate=PolicyGate(settings, resolver=public_dns)) as engine:
        monkeypatch.setattr(engine.page_recovery, "_recover_browser", engine.recover_page)
        document = await engine.scrape(URL, ScrapeOptions(fresh=True))
    assert document.ok and document.markdown == "# Requested article"
    assert document.tier == "browser_recovery"
    assert engine.calls == 1


def test_recovery_changes_cache_identity():

    enabled = ScrapeOptions.model_validate({"browser_recovery": True})
    disabled = ScrapeOptions.model_validate({"browser_recovery": False})
    assert document_key(URL, enabled) != document_key(URL, disabled)


@pytest.mark.parametrize(
    "kind", ["http_403", "http_429", "rate_limited", "login_required", "consent_required"]
)
async def test_other_walls_never_start_recovery(monkeypatch, kind):
    settings = Settings()
    gate = PolicyGate(settings, resolver=public_dns)
    recovery = controller.BrowserRecovery(settings, gate, asyncio.Semaphore(1))

    async def unexpected(*args, **kwargs):
        pytest.fail("Non-bot failure must not launch a browser")

    monkeypatch.setattr(controller, "read_with_artifact", unexpected)
    blocked = Document(
        url=URL,
        final_url=URL,
        status="blocked",
        fetched_at=datetime.now(UTC),
        block=BlockInfo(kind=kind, evidence="fixture", suggestion="Stop"),
    )
    assert (
        await recovery.recover(blocked, ScrapeOptions(browser_recovery=True), time.monotonic() + 75)
        is None
    )


@pytest.mark.parametrize(
    "disabled, seconds, denied", [(True, 75, False), (False, 1, False), (False, 75, True)]
)
async def test_disabled_deadline_and_retry_veto_do_not_launch(
    monkeypatch, disabled, seconds, denied
):
    settings = Settings(policy=[{"host": "example-forum.com", "retry_on_block": not denied}])
    gate = PolicyGate(settings, resolver=public_dns)
    recovery = controller.BrowserRecovery(settings, gate, asyncio.Semaphore(1))

    async def unexpected(*args, **kwargs):
        pytest.fail("Disallowed recovery must not launch")

    monkeypatch.setattr(controller, "read_with_artifact", unexpected)
    blocked = Document(
        url=URL,
        final_url=URL,
        status="blocked",
        fetched_at=datetime.now(UTC),
        block=BlockInfo(kind="cloudflare_challenge", evidence="fixture", suggestion="Stop"),
    )
    result = await recovery.recover(
        blocked, ScrapeOptions(browser_recovery=not disabled), time.monotonic() + seconds
    )
    assert result is None or result.document.status == "blocked"
    if seconds == 1:
        assert "browser_recovery_skipped_deadline" in result.document.diagnostics.warnings


async def test_recovered_cache_rechecks_final_host():
    settings = Settings(policy=[{"host": "other.example-forum.com", "retry_on_block": False}])
    recovery = controller.BrowserRecovery(
        settings, PolicyGate(settings, resolver=public_dns), asyncio.Semaphore(1)
    )
    doc = Document(
        url=URL,
        final_url="https://other.example-forum.com/article",
        status="ok",
        tier="browser_recovery",
        markdown="Article",
        fetched_at=datetime.now(UTC),
    )
    assert not await recovery.can_reuse(doc, ScrapeOptions(browser_recovery=True))


@pytest.mark.parametrize("candidate_status", ["error", "ok", "rate_limit"])
async def test_recovery_result_and_shared_slot_are_preserved(monkeypatch, candidate_status):
    settings = Settings()
    slots = asyncio.Semaphore(1)
    recovery = controller.BrowserRecovery(
        settings, PolicyGate(settings, resolver=public_dns), slots
    )
    blocked = Document(
        url=URL,
        final_url=URL,
        status="blocked",
        fetched_at=datetime.now(UTC),
        block=BlockInfo(kind="cloudflare_challenge", evidence="fixture", suggestion="Open browser"),
    )

    async def read(url, *, budget_s, settings, gate, options):
        assert url == URL and budget_s == 40 and slots.locked()
        assert options.mode == "full" and options.include_images
        candidate = blocked.model_copy(
            update={
                "status": "ok" if candidate_status == "ok" else "error",
                "tier": "browser_recovery",
                "markdown": ("This fixture has enough readable text to represent an article. " * 6)
                if candidate_status == "ok"
                else "",
                "http_status": 429 if candidate_status == "rate_limit" else 200,
                "meta": {"retry_after": "120"} if candidate_status == "rate_limit" else {},
                "block": None,
            }
        )
        return controller.RecoveryRead(candidate)

    monkeypatch.setattr(controller, "read_with_artifact", read)
    result = await recovery.recover(
        blocked,
        ScrapeOptions(browser_recovery=True, mode="full", include_images=True),
        time.monotonic() + 75,
    )
    assert result is not None and not slots.locked()
    if candidate_status == "ok":
        assert (
            result.document.markdown
            == ("This fixture has enough readable text to represent an article. " * 6)
            and result.document.tier == "browser_recovery"
        )
    elif candidate_status == "rate_limit":
        assert result.document.http_status == 429 and result.document.block.kind == "rate_limited"
        assert result.document.meta["retry_after"] == "120"
    else:
        assert result.document.status == "blocked" and result.document.block == blocked.block
        assert "browser_recovery_failed" in result.document.diagnostics.warnings


async def test_skipped_recovery_keeps_original_snapshot():
    settings = Settings()
    blocked = Document(
        url=URL,
        final_url=URL,
        status="blocked",
        fetched_at=datetime.now(UTC),
        block=BlockInfo(kind="cloudflare_challenge", evidence="fixture", suggestion="Stop"),
    )
    snapshot = PageSnapshot(URL, URL, Node("html"), http_status=403)
    async with Engine(settings, gate=PolicyGate(settings, resolver=public_dns)) as engine:
        result = await engine.page_recovery._recover_browser(
            ScrapeResult(blocked, snapshot),
            ScrapeOptions(browser_recovery=True),
            time.monotonic() + 1,
        )
    assert result.snapshot is snapshot
    assert "browser_recovery_skipped_deadline" in result.document.diagnostics.warnings


@pytest.mark.parametrize(
    ("body", "kind"),
    [
        ("<main>Forbidden</main>", "http_403"),
    ],
)
async def test_terminal_refusal_never_enters_the_optional_queue(monkeypatch, body, kind):
    blocked = reading(body, status=403)
    assert blocked.block and blocked.block.kind == kind
    settings = Settings()
    recovery = controller.BrowserRecovery(
        settings, PolicyGate(settings, resolver=public_dns), asyncio.Semaphore(1)
    )

    async def unexpected(*args, **kwargs):
        pytest.fail("A terminal refusal must finish before the optional browser stage")

    monkeypatch.setattr(controller, "read_with_artifact", unexpected)
    assert (
        await recovery.recover(blocked, ScrapeOptions(browser_recovery=True), time.monotonic() + 75)
        is None
    )
