"""Authored shop with a canonical page, a stale slug, customer reviews and a video list."""

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from hearth.config.connected_browser import catalog
from hearth.connected_browser.protocol import Capture
from hearth.connected_browser.reader import document_from_capture
from hearth.engine.direct.client import RawResource
from hearth.engine.document.assemble import from_snapshot
from hearth.engine.http_first.extract import layout_free_snapshot
from hearth.models import Document, ScrapeOptions
from tests.support.shop_identity import ALIAS, ORIGIN, PATH, SKU, item, page

type Reader = Callable[[str, str], Document]


@pytest.fixture(params=["public", "connected"])
def read(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Reader:
    route = catalog.Route(bare="/product/{slug}/{id}", id=r"[A-Z0-9]+")
    short = catalog.Route(bare="/p/{id}", aliases=("/p/{id}/{slug}",), id=r"[A-Z0-9]+")
    layout = catalog.Layout(hosts=("www.workshop.example",), routes=(route, short))
    monkeypatch.setattr(catalog, "_paths", catalog._paths.__wrapped__)
    monkeypatch.setattr(catalog, "_layouts", lambda: {"fixture": layout})
    monkeypatch.setattr(catalog, "_origins", lambda: {"https://www.workshop.example": "fixture"})

    def render(markup: str, path: str) -> Document:
        url = ORIGIN + path
        snap = layout_free_snapshot(
            RawResource(url, url, 200, {}, markup.encode(), datetime.now(UTC))
        )
        if request.param == "public":
            return from_snapshot(snap, ScrapeOptions())
        monkeypatch.setattr("hearth.connected_browser.reader.decode_snapshot", lambda *a, **k: snap)
        cap = Capture(
            id="fixture",
            url=url,
            final_url=url,
            http_status=200,
            incomplete=True,
            snapshot={"documents": [{"nodes": {}}]},
        )
        return document_from_capture(cap, ScrapeOptions(), product_page=True)

    return render


def test_three_body_scripts_identify_the_item_despite_the_stale_slug(read: Reader) -> None:
    doc = read(page(item()), PATH)
    facts, source, body = doc.markdown.partition("*Product facts from JSON-LD.*")
    assert doc.ok and doc.meta.get("product_source") == "JSON-LD"
    assert source and facts.count("**Price**") == 1 and "**Price** USD 348" in facts
    assert "**Seller** Workshop" in facts and "**Availability** In stock" in facts
    assert "$348.00" in body and "$34800" not in body
    assert "product_price_missing" not in doc.diagnostics.warnings
    assert ("connected_browser_incomplete" in doc.diagnostics.warnings) == (
        doc.tier == "connected_browser"
    )


@pytest.mark.parametrize(
    ("path", "extra", "head"),
    [
        (f"/product/{SKU}/GL9P24", "", ""),
        (PATH + f"?sku={SKU}", "", ""),
        (PATH, f"<p>SKU: <span>{SKU}</span></p>", ""),
        (PATH, f"<p><span>SKU:</span> <span>{SKU}</span></p>", ""),
        (PATH, f"<dl><dt>SKU</dt><dd>{SKU}</dd></dl>", ""),
        (PATH, "", f'<meta property="product:retailer_item_id" content="{SKU}">'),
    ],
)
def test_page_sku_is_independent_product_identity(
    read: Reader, path: str, extra: str, head: str
) -> None:
    doc = read(page(item("/items/old-address"), path=path, extra=extra, head=head), path)
    assert doc.meta.get("product_source") == "JSON-LD" and "**Price** USD 348" in doc.markdown


@pytest.mark.parametrize("data", [None, item("/product/other/OTHER")])
def test_video_list_cannot_silence_the_heading_fallback(read: Reader, data: object) -> None:
    doc = read(page(data), PATH)
    assert doc.meta.get("product_source") == "page heading, page text"
    assert "**Product** Brass desk lamp" in doc.markdown
    # The amount under the item's heading is its price, read from the text (text_price.py).
    assert "**Price** $348.00 (read from the page text)" in doc.markdown
    assert "product_price_missing" not in doc.diagnostics.warnings
    reasons = [w for w in doc.diagnostics.warnings if w.startswith("product_data_unused:")]
    assert reasons == ([] if data is None else ["product_data_unused:url_mismatch"])


def test_listing_that_embeds_products_never_reports_an_item_price(read: Reader) -> None:
    path = "/lighting/search?q=GL9P24"
    data = [{"@type": "SearchResultsPage"}, item(), item("/product/shade/OTHER", "123")]
    doc = read(page(data, path=path), path)
    assert "product_source" not in doc.meta and "**Price**" not in doc.markdown
    assert "product_price_missing" not in doc.diagnostics.warnings


def test_an_item_list_member_is_not_the_primary_product(read: Reader) -> None:
    path = "/collection/GL9P24"
    data = [
        {**item(), "@id": "#one"},
        {**item("/items/other", "123"), "@id": "#two"},
        {
            "@type": "ItemList",
            "itemListElement": [
                {"@type": "ListItem", "item": {"@id": ref}} for ref in ("#one", "#two")
            ],
        },
    ]
    doc = read(page(data, path=path), path)
    assert "product_source" not in doc.meta and "**Price**" not in doc.markdown


@pytest.mark.parametrize(
    ("path", "other", "extra"),
    [
        ("/p/A1/brass", "/p/B2/brass", ""),
        ("/item.php", "/item.php?id=123", ""),
        ("/item.php?sku=123", "/item.php?productId=456", ""),
        (PATH, "https://elsewhere.example" + ALIAS, ""),
        (f"/product/{SKU}1/GL9P24", "/items/elsewhere", ""),
        (PATH, "/items/elsewhere", f"<section><h1>Spare shade</h1><p>SKU: {SKU}</p></section>"),
    ],
)
def test_another_items_identifier_does_not_supply_the_price(
    read: Reader, path: str, other: str, extra: str
) -> None:
    doc = read(page(item(other), path=path, extra=extra), path)
    assert "**Price** USD 348" not in doc.markdown


def test_sibling_feedback_preserves_an_independently_labelled_sku(read: Reader) -> None:
    data = [item("/items/stale"), {"@type": "Review", "name": "A customer review"}]
    markup = page(
        data, head='<meta property="og:type" content="product">', extra=f"<p>SKU: {SKU}</p>"
    )
    assert "**Price** USD 348" in read(markup, PATH).markdown


def test_identified_product_with_no_usable_fields_reports_why(read: Reader) -> None:
    doc = read(page({"@type": "Product", "url": ALIAS}), PATH)
    assert doc.meta.get("product_source") == "page heading, page text"
    assert "**Price** $348.00 (read from the page text)" in doc.markdown
    assert "product_data_unused:no_facts" in doc.diagnostics.warnings
