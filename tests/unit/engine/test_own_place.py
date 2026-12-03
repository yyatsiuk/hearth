"""The reader's own store and place are withheld from shop pages on the public route."""

from datetime import UTC, datetime

import pytest

from hearth.engine.direct.client import RawResource
from hearth.engine.direct.static_html import read_html
from hearth.engine.extract.place.own import withhold_own_place
from hearth.engine.http_first.extract import layout_free_snapshot
from hearth.models import ScrapeOptions
from hearth.offers.products.join import assemble
from hearth.offers.products.query import ProductQuery
from hearth.offers.products.reader import project
from hearth.offers.products.render import render
from hearth.offers.products.shops import SHOPS
from tests.support.own_place_pages import (
    BESTBUY_SEARCH,
    PLACES,
    STORE,
    TARGET,
    TARGET_SEARCH,
    UNCHANGED,
    WALMART,
)
from tests.support.shop_page import reading

MARKED_STORE = "\\[the reader's own store is withheld\\]"
MARKED_PLACE = "\\[the reader's own place is withheld\\]"


def _leaks(text: str) -> list[str]:
    return [p for p in PLACES if p in text]


@pytest.mark.parametrize(
    ("page", "count", "kept"),
    [
        (
            TARGET,
            7,
            (
                f"- **Pickup** Pickup at {MARKED_STORE}",
                f"- **Store** Pickup at {MARKED_STORE}",
                f"- **Location** Ship to {MARKED_PLACE}",
                "- **Delivery** Arrives by Wed, Nov 25",
                "Ready tomorrow",
                f"Out of stock at {MARKED_STORE}",
                "Made in Shelbyville.",
            ),
        ),
        (
            WALMART,
            11,
            (
                f"- **Pickup** Pickup as soon as tomorrow at {MARKED_STORE}",
                f"- **Shipping** Shipping, arrives tomorrow to {MARKED_PLACE}",
                f"- **Location** {MARKED_PLACE} • {MARKED_STORE}",
                f"Pickup from {MARKED_STORE}",
                "Aisle F5",
            ),
        ),
        (BESTBUY_SEARCH, 4, (f"Pick up at {MARKED_STORE} today",)),
    ],
)
def test_a_shop_page_keeps_its_availability_and_loses_the_readers_place(
    page: tuple[str, str], count: int, kept: tuple[str, ...]
) -> None:
    url, html = page
    doc = reading(html, url=url)
    assert doc.ok, doc.error
    assert _leaks(doc.model_dump_json()) == [], doc.markdown
    assert [line for line in kept if line not in doc.markdown] == [], doc.markdown
    assert f"own_place_withheld:{count}" in doc.diagnostics.warnings


@pytest.mark.parametrize("name", sorted(UNCHANGED))
def test_a_place_named_for_another_reason_stays(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    url, html = UNCHANGED[name]
    doc = reading(html, url=url)
    monkeypatch.setattr(
        "hearth.engine.document.assemble.withhold_own_place", lambda root, url: (root, 0)
    )
    assert doc.markdown == reading(html, url=url).markdown
    assert "00000" in doc.markdown and not any("own_place" in w for w in doc.diagnostics.warnings)


def test_a_second_pass_finds_nothing_left() -> None:
    url, html = WALMART
    snapshot = layout_free_snapshot(
        RawResource(url, url, 200, {}, html.encode(), datetime.now(UTC))
    )
    once, count = withhold_own_place(snapshot.root, url)
    assert count == 11 and withhold_own_place(once, url)[1] == 0


def test_search_cards_name_no_store_in_rows() -> None:
    url, html = TARGET_SEARCH
    raw = RawResource(url, url, 200, {}, html.encode(), datetime.now(UTC))
    doc = reading(html, url=url)
    page = project(doc, layout_free_snapshot(raw), SHOPS["target"], "inventory")
    (row,) = SHOPS["target"].parse(page)
    assert (row.stock, row.stock_where) == ("Only 2 left", "[the reader's own store is withheld]")
    rendered = render(assemble(ProductQuery(model="Desk lamp"), (row,), (), ()))
    assert _leaks(rendered + page.model_dump_json()) == [], rendered
    assert "Only 2 left at [the reader's own store is withheld]" in rendered


def test_the_static_reader_leaves_a_shop_page_to_the_snapshot_readers() -> None:
    para = "<p>This desk lamp has a brass arm, a weighted base and a warm bulb for reading.</p>"
    body = f"<title>Lamp</title><main><h1>Desk lamp</h1>{para * 8}<p>Pickup at {STORE}.</p></main>"

    def read(url: str) -> object:
        headers = {"content-type": "text/html"}
        raw = RawResource(url, url, 200, headers, body.encode(), datetime.now(UTC))
        return read_html(raw, ScrapeOptions())

    assert read("https://www.example-forum.com/p/desk-lamp/-/A-12345678") is not None
    assert read(TARGET[0]) is None
