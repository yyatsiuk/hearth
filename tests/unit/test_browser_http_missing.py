"""Missing optional code remains visible after the normal browser continues."""

import sys
import time
from datetime import UTC, datetime

from hearth.config import Settings
from hearth.engine.direct import RawResource
from hearth.engine.resources import from_raw
from hearth.engine.router import Engine, ScrapeResult
from hearth.models import ScrapeOptions
from tests.support.engine_defaults import NullCache, SchemeGate


def test_experimental_settings_change_daemon_identity():
    baseline = Settings().policy_hash
    assert Settings(browser_http={"enabled": True}).policy_hash != baseline
    assert Settings(browser_recovery={"enabled": True}).policy_hash != baseline


async def test_missing_extra_preserves_warning_on_browser_result(monkeypatch):
    url = "https://example-forum.com/file.pdf"
    source = RawResource(
        url, url, 403, {"cf-mitigated": "challenge"}, b"Bot check", datetime.now(UTC)
    )
    monkeypatch.setitem(sys.modules, "hearth.engine.browser_http.client", None)

    async def direct(*args, **kwargs):
        return source

    async def browser(*args, **kwargs):
        return ScrapeResult(from_raw(source))

    async with Engine(Settings(), gate=SchemeGate(), cache=NullCache(), passes=None) as engine:
        monkeypatch.setattr(engine.direct, "fetch", direct)
        monkeypatch.setattr(engine, "_browser_scrape", browser)
        result = await engine._page_tiers(
            url, ScrapeOptions(browser_http=True), time.monotonic() + 10, True
        )
    assert result.document.status == "blocked"
    assert "browser_http_unavailable" in result.document.diagnostics.warnings
