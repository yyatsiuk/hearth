"""Missing optional code remains visible after the normal browser continues."""

import sys
import time
from datetime import UTC, datetime

from hearth.config import Settings
from hearth.engine.direct.client import RawResource
from hearth.engine.direct.resources import from_raw
from hearth.engine.result import ScrapeResult
from hearth.engine.router import Engine
from hearth.models import ScrapeOptions
from tests.support.browser_read import install_browser_read
from tests.support.engine_defaults import NullCache, SchemeGate


def test_experimental_settings_change_daemon_identity():
    baseline = Settings().policy_hash
    assert Settings(browser_http={"enabled": True}).policy_hash != baseline
    assert Settings(browser_recovery={"enabled": True}).policy_hash != baseline


def test_setting_added_later_changes_the_fingerprint_only_when_set():
    # A hearth process started before `public_html` existed computes the fingerprint
    # without it. While the field holds its default the two must agree, or every call of
    # that process stops the daemon (the live install, 2026-11-18).
    assert "public_html" not in Settings().policy_inputs()["browser_http"]
    switched = Settings(browser_http={"public_html": True})
    assert switched.policy_inputs()["browser_http"]["public_html"] is True
    assert switched.policy_hash != Settings().policy_hash


def test_default_fingerprint_inputs_do_not_grow():
    """A field added to a fingerprinted section must be listed in `config._LATER_FIELDS`.

    Otherwise an update changes the fingerprint of an unchanged configuration, and every
    hearth process that was already running replaces the daemon on each of its calls.
    """
    inputs = Settings().policy_inputs()
    sections = ("browser_recovery", "browser_http", "connected_browser", "fallback", "routing")
    assert {name: sorted(inputs[name]) for name in sections} == FINGERPRINTED_BY_DEFAULT


FINGERPRINTED_BY_DEFAULT = {
    "browser_http": ["enabled", "timeout_s"],
    "browser_recovery": ["enabled", "profile", "timeout_s"],
    "connected_browser": ["allow_mcp", "login_fallback_origins"],
    "fallback": ["firecrawl"],
    "routing": ["batch", "crawl", "eval", "scrape"],
}


async def test_missing_extra_preserves_warning_on_browser_result(monkeypatch):
    url = "https://example-forum.com/file.pdf"
    source = RawResource(
        url, url, 403, {"cf-mitigated": "challenge"}, b"Bot check", datetime.now(UTC)
    )
    monkeypatch.setitem(sys.modules, "hearth.engine.impersonate.client", None)

    async def direct(*args, **kwargs):
        return source

    async def browser(*args, **kwargs):
        return ScrapeResult(from_raw(source))

    async with Engine(Settings(), gate=SchemeGate(), cache=NullCache(), passes=None) as engine:
        monkeypatch.setattr(engine.direct, "fetch", direct)
        install_browser_read(monkeypatch, engine, browser)
        result = await engine.public.tiers(
            url, ScrapeOptions(browser_http=True), time.monotonic() + 10, True
        )
    assert result.document.status == "blocked"
    assert "browser_http_unavailable" in result.document.diagnostics.warnings
