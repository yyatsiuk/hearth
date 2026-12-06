from pathlib import Path

import pytest

from hearth.cache.store import SQLiteCache
from hearth.config import Settings
from hearth.engine.result import ScrapeResult
from hearth.fallback.credits import CreditLedger
from hearth.fallback.firecrawl import FirecrawlClient
from hearth.models import ScrapeOptions
from hearth.output.document import render_header
from hearth.policy.gate import PolicyGate
from tests.support.fake_firecrawl import (
    KEY,
    Reply,
    fake_firecrawl,
    ledger,
    response,
)
from tests.support.fake_firecrawl import (
    settings as provider_settings,
)
from tests.support.public_ladder import ScriptedPublicEngine
from tests.support.shop_page import FORM, PROMPT, URL, reading


@pytest.mark.slow
async def test_button_check_reaches_only_the_enabled_paid_reader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The 7.5 s provider floor is covered by the fallback credit tests. This one checks
    # that the paid reader is the only one asked, and that the charge is recorded.
    monkeypatch.setattr(
        "hearth.policy.gate.PolicyGate.set_service_floor", lambda self, url, delay: None
    )
    monkeypatch.setattr("hearth.fallback.credits._START_INTERVAL_S", 0.0)
    monkeypatch.setattr("hearth.fallback.dispatch_gate._INTERVAL_S", 0.0)

    class Shop(ScriptedPublicEngine):
        async def read_public(
            self, url: str, options: ScrapeOptions, deadline: float, retry_on_block: bool
        ) -> ScrapeResult:
            assert url == URL
            return ScrapeResult(reading(PROMPT + FORM))

    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    monkeypatch.setenv("HEARTH_TEST_FIRECRAWL_KEY", KEY)
    product = "# Desk lamp\n\nPrice USD 12.50. In stock."
    with fake_firecrawl(Reply(response(markdown=product))) as api:

        async def fixture_dns(host: str) -> tuple[str, ...]:
            assert host in {"example-forum.com", "127.0.0.1"}
            return ("93.184.216.34" if host == "example-forum.com" else host,)

        settings = Settings(
            policy_defaults={"allow_private_hosts": True},
            # The paid reader alone: the recovery browser, on by default, has its own tests.
            browser_recovery={"enabled": False},
            fallback={
                "firecrawl": {
                    "enabled": True,
                    "credentials": "env:HEARTH_TEST_FIRECRAWL_KEY",
                    "api_url": api.url,
                }
            },
        )
        async with Shop(
            settings, gate=PolicyGate(settings, resolver=fixture_dns), cache=SQLiteCache()
        ) as engine:
            disabled = await engine.scrape(URL, ScrapeOptions(fallback=False))
            assert disabled.status == "blocked" and not api.requests
            doc = await engine.scrape(URL)
        assert len(api.requests) == 1, doc
    assert doc.ok and doc.markdown == product
    assert "via firecrawl (fallback, 1 credits)" in render_header(doc)
    usage = await CreditLedger().usage()
    assert (usage.calls, usage.used, usage.recovered, usage.reserved) == (1, 1, 1, 0)


@pytest.mark.parametrize("page_title", ["", "# Store\n\n"])
async def test_provider_echo_of_the_same_button_check_is_still_a_charged_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, page_title: str
) -> None:
    monkeypatch.setenv("HEARTH_TEST_FIRECRAWL_KEY", KEY)
    original = reading("<title>Store</title>" + PROMPT + FORM)
    credits = ledger(tmp_path)
    with fake_firecrawl(
        Reply(response(markdown=page_title + "#### Press the button to proceed.\n\nPrivacy"))
    ) as api:
        async with FirecrawlClient(provider_settings(api.url), credits) as client:
            doc = await client.recover(original)
    assert doc.status == "blocked" and doc.block and doc.block.kind == "waf_generic"
    assert not doc.markdown and not doc.stats.words
    usage = await credits.usage()
    assert (usage.used, usage.recovered) == (1, 0)
