"""A successful provider HTTP response can still contain a withheld-content wall."""

import json
from pathlib import Path

import pytest

from hearth.cache.store import SQLiteCache
from hearth.fallback.firecrawl import FirecrawlClient
from hearth.models import DocStats, Document, ScrapeOptions, Status
from tests.support.fake_firecrawl import (
    KEY,
    URL,
    Reply,
    blocked,
    fake_firecrawl,
    ledger,
    response,
    settings,
)


async def recover_content(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    title: str,
    markdown: str,
    landed: str | None = None,
) -> Document:
    monkeypatch.setenv("HEARTH_TEST_FIRECRAWL_KEY", KEY)
    payload = response(markdown=markdown)
    payload["data"]["metadata"]["title"] = title
    if landed:
        payload["data"]["metadata"]["url"] = landed
    credits = ledger(tmp_path)
    original = blocked()
    with fake_firecrawl(Reply(payload)) as api:
        async with FirecrawlClient(settings(api.url), credits) as client:
            result = await client.recover(original)
        assert len(api.requests) == 1, "A charged content wall must not trigger another scrape"
        assert json.loads(api.requests[0].body)["url"] == URL
    usage = await credits.usage()
    assert (usage.used, usage.reserved, usage.uncertain, usage.calls) == (1, 0, 0, 1)
    assert result.diagnostics.attempts == original.diagnostics.attempts + 1
    assert result.url == result.final_url == URL
    assert result.tier == "fallback"
    assert result.meta == {"provider": "firecrawl", "credits_used": "1"}
    assert result.http_status == 200
    return result


@pytest.mark.parametrize(
    ("title", "markdown", "status", "kind"),
    [
        pytest.param(
            "安全验证 - 示例",
            "# 安全验证\n\n请您登录后查看更多专业优质内容。",
            "login_wall",
            "login_required",
            id="chinese-login-prompt",
        ),
        pytest.param(
            "安全验证 - 示例",
            "# 安全验证\n\n请您登录后查看更多专业优质内容。\n\n"
            "[登录](/account/unhuman?need_login=true)",
            "login_wall",
            "login_required",
            id="chinese-login-link-original-url-unchanged",
        ),
        pytest.param(
            "Sign in to Example",
            "# Sign in\n\nPlease sign in to continue reading this article.",
            "login_wall",
            "login_required",
            id="english-login",
        ),
        pytest.param(
            "Just a moment...",
            "Checking your browser before continuing.",
            "blocked",
            "cloudflare_challenge",
            id="cloudflare-interstitial",
        ),
        pytest.param(
            "Security check",
            "# Security check\n\nVerify you are human to continue.",
            "blocked",
            "waf_generic",
            id="human-check-without-dom",
        ),
        pytest.param(
            "Consent required",
            "# Consent required\n\nChoose your privacy preferences before continuing.",
            "consent_wall",
            "consent_required",
            id="consent-interstitial",
        ),
    ],
)
async def test_provider_success_containing_wall_is_not_readable_or_successfully_cached(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    title: str,
    markdown: str,
    status: Status,
    kind: str,
) -> None:
    document = await recover_content(tmp_path, monkeypatch, title, markdown)
    assert document.status == status
    assert not document.ok
    assert document.markdown == ""
    assert document.stats == DocStats()
    assert document.block is not None and document.block.kind == kind
    assert document.block.evidence and document.block.suggestion
    assert document.error is None
    cache = SQLiteCache(tmp_path / "cache.db")
    options = ScrapeOptions(fallback=True)
    await cache.put(URL, options, document)
    cached = await cache.get(URL, options)
    if status == "blocked":
        assert cached is not None and cached.status == "blocked" and not cached.ok
        assert cached.markdown == "" and cached.block == document.block
    else:
        assert cached is None


async def test_provider_reporting_a_home_landing_cannot_restore_the_requested_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = await recover_content(
        tmp_path, monkeypatch, "Welcome", "# Our storefront", "https://example.com/"
    )
    assert doc.status == "not_found" and doc.block and doc.block.kind == "home_redirect"
    assert not doc.markdown
