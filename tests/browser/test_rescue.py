"""A page Chrome cannot finish in time is answered with its HTML read over plain HTTP."""

import time

import pytest
from tests.support.platform import SLOW_MACHINE

from hearth.config import Settings
from hearth.engine import Engine
from hearth.models import ScrapeOptions

pytestmark = pytest.mark.browser
LIMIT = 4.0 * SLOW_MACHINE


async def test_a_page_chrome_cannot_finish_is_read_over_plain_http(fixture_server: str) -> None:
    async with Engine(Settings(http_rescue={"after_s": 0.5})) as engine:
        started = time.monotonic()
        busy = await engine.scrape(fixture_server + "/busy", ScrapeOptions(timeout_s=LIMIT))
        elapsed = time.monotonic() - started
        # The given-up read closed its page; Chrome still reads the next page.
        after = await engine.scrape(fixture_server + "/article", ScrapeOptions(timeout_s=15))
        assert not engine.browser._unsafe
    assert busy.status == "ok", busy.error
    assert busy.tier == "direct" and busy.meta["html_source"] == "http_rescue"
    assert busy.diagnostics.warnings == ("browser_timeout",)
    assert "the standby waits until the lag reaches zero" in busy.markdown
    assert elapsed < LIMIT + SLOW_MACHINE  # at the deadline at the latest, plus a late wake-up
    assert after.ok and after.tier == "browser" and "| alpha | 42 |" in after.markdown
