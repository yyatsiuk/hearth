"""A page read through the user's browser never carries the account holder's identity."""

import asyncio
import json
from pathlib import Path

import pytest

from hearth.config import Settings
from hearth.connected_browser.protocol import Capture, Hello
from hearth.connected_browser.service import ConnectedBrowser
from hearth.engine.snapshot.model import Node
from hearth.models import ScrapeOptions
from hearth.output.render import save_section
from hearth.policy.gate import PolicyGate
from tests.support.signed_in_shops import AMAZON, PAGES, WITHHELD, connected_reading
from tests.unit.engine.test_after_check_router import Spy, blocked, connected_browser, scrape
from tests.unit.engine.test_recovery_router import PAGE, FakeBrowser, StoreCache

MARKED = "the account's saved delivery location is withheld"
CITY = "Springfield"  # the fixtures' invented city, in every store name
STORE = "\\[the reader's own store is withheld\\]"
# Per shop: what a reader still needs, and how many pieces were withheld. A store a stock or
# pickup line names is the one the shop chose for the account: withheld, its words kept.
KEPT = {
    "amazon": (
        5,
        "**Price** $12.50",
        "**Availability** In Stock",
        "**Delivery** FREE delivery Tomorrow",
        "Ships from and sold by Example Seller.",
        f"\\[{MARKED}\\]",
    ),
    "walmart": (
        6,
        "**Seller** Example Seller",
        f"**Pickup** Pickup as soon as tomorrow at {STORE}",
        f"**Shipping** Shipping, arrives tomorrow to \\[{MARKED}\\]",
        f"Only 2 left at {STORE}",
    ),
    "target": (
        5,
        "**Seller** Target",
        "**Delivery** Arrives by Wed, Nov 25",
        f"**Location** Ship to \\[{MARKED}\\]",
        f"Only 2 left at {STORE}",
    ),
    "bestbuy": (
        4,
        "**Seller** Best Buy",
        f"Shipping to \\[{MARKED}\\]",
        "Get it by Fri, Nov 28",
        f"Pick up at {STORE} today",
    ),
    "homedepot": (
        5,
        "**Seller** The Home Depot",
        "Ship to Home",
        "Get it by Fri, Nov 28",
        f"Delivering to \\[{MARKED}\\]",
        f"Pickup: 12 in stock at {STORE}",
    ),
}

ARTICLE = """<title>Delivery notes</title><main><h1>Delivery notes</h1>
<h2 id="ship-to-production">Ship to production</h2>
<p>We deliver to Hello, Kitty fans in 00000 every week.</p>
<p>Hello, Kitty fans: we ship to Springfield 00000.</p>
<p>Deliver to customers in 00000 within two days.</p>
<section id="zip-code"><h2>Zip code rules</h2><p>Each parcel names the zip code of the
depot that sends it, so a reader can tell which depot answers a question.</p></section>
<p>Write to press@example.org for press questions.</p></main>"""


@pytest.mark.parametrize("shop", sorted(PAGES))
def test_signed_in_shop_pages_keep_the_offer_and_lose_the_account(
    shop: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    url, html = PAGES[shop]
    doc = connected_reading(monkeypatch, url, html)
    count, *kept = KEPT[shop]
    assert doc.ok, doc.error
    assert [s for s in (*WITHHELD, CITY) if s in doc.model_dump_json()] == []
    assert [line for line in kept if line not in doc.markdown] == [], doc.markdown
    assert f"connected_browser_identity_omitted:{count}" in doc.diagnostics.warnings


def test_prose_about_delivery_and_greetings_is_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    url = "https://www.amazon.com/gp/help/delivery-notes"
    doc = connected_reading(monkeypatch, url, ARTICLE, product=False)
    monkeypatch.setattr(
        "hearth.connected_browser.reader.withhold_identity",
        lambda root, url: (root, 0),
    )
    untouched = connected_reading(monkeypatch, url, ARTICLE, product=False)
    assert doc.markdown == untouched.markdown
    assert "We deliver to Hello, Kitty fans in 00000 every week." in doc.markdown
    assert "## Ship to production" in doc.markdown and "press@example.org" in doc.markdown
    assert not [w for w in doc.diagnostics.warnings if "identity_omitted" in w]


async def test_the_cache_and_a_saved_file_hold_no_withheld_string(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    spy = Spy(connected_reading(monkeypatch, *AMAZON))
    cache = StoreCache()
    result = await scrape(
        monkeypatch,
        FakeBrowser({PAGE: blocked()}),
        connected_browser(monkeypatch, spy),
        cache=cache,
    )
    assert result.tier == "connected_browser" and "Desk lamp" in result.markdown
    saved = save_section(result, None, tmp_path / "read.md", [tmp_path])
    stored = [doc.model_dump_json() for doc in cache.puts]
    written = await asyncio.to_thread(Path(saved or "").read_text)
    assert [s for s in WITHHELD if any(s in text for text in (*stored, written))] == []


async def test_a_redaction_that_raises_returns_no_page(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(root: Node, url: str) -> tuple[Node, int]:
        raise RuntimeError("unexpected page shape")

    monkeypatch.setattr("hearth.connected_browser.reader.withhold_identity", broken)
    browser = ConnectedBrowser(PolicyGate(Settings()))
    session = browser.connect(
        Hello(version=1, connected=True, origins=("https://example-forum.com",))
    )
    url = "https://example-forum.com/a"
    task = asyncio.create_task(browser.scrape(url, ScrapeOptions()))
    command = await browser.next_command(session)
    raw = await asyncio.to_thread(Path("tests/fixtures/own-article-cdp.json").read_text)
    await browser.event(
        session,
        Capture(
            id=command["id"], url=url, final_url=url, http_status=200, snapshot=json.loads(raw)
        ),
    )
    result = await task
    assert not result.ok and not result.markdown and result.stats.words == 0
    assert "invalid or unsupported capture" in (result.error or "")
    await browser.close()
