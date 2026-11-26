"""One product call over a fake reader: refusals, a settling product page, the reply."""

from datetime import UTC, datetime

import pytest

from hearth.cars.contracts import ReadTarget
from hearth.models import BlockInfo, Document
from hearth.products import service
from hearth.products.contracts import Card, ProductPage
from hearth.products.query import ProductQuery
from hearth.products.render import render
from hearth.products.service import research

AT = datetime(2026, 11, 26, tzinfo=UTC)
ITEM = "https://www.target.com/p/sony-headphones/-/A-94760871?preselect=94649372"
CARD = Card(
    href=ITEM,
    texts=("$349.99", "reg", "$458.99", "Sale", "Sony", "WH-1000XM6 Wireless Headphones"),
    labels=("Sony WH-1000XM6 Wireless Headphones",),
)


async def _read(target: ReadTarget) -> Document:
    url = target.url
    if "walmart.com" in url:
        block = BlockInfo(kind="perimeterx", evidence="challenge", suggestion="")
        return Document(
            url=url, final_url=url, status="blocked", http_status=200, block=block, fetched_at=AT
        )
    if url == ITEM:
        title = "Sony WH-1000XM6 Wireless Noise-Canceling Headphones - Black : Target"
        return ProductPage(url=url, final_url=url, status="ok", title=title, fetched_at=AT)
    cards = (CARD,) if "target.com" in url else ()
    return ProductPage(url=url, final_url=url, status="ok", cards=cards, fetched_at=AT)


async def test_a_product_page_settles_the_colour_and_a_refusal_is_reported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service, "_SPACING_S", 0.0)
    report = await research(ProductQuery(model="Sony WH-1000XM6", features=("black",)), _read)
    assert [(o.listing.store, str(o.listing.price)) for o in report.offers] == [
        ("Target", "349.99")
    ]
    statuses = {(c.source, c.status) for c in report.coverage}
    assert ("walmart", "refused") in statuses
    assert ("target", "ok") in statuses
    text = render(report)
    assert f"1. $349.99 at Target · sale, reg $458.99 · <{ITEM}>" in text
    assert "Not stated on most rows: condition, stock, shipping, seller." in text
    assert report.offers[0].not_stated == ("condition", "stock", "shipping", "sold_by")
    assert "5 of 6 stores read; Walmart: refused (perimeterx check)." in text.splitlines()[0]
    assert "Product pages read · Target 1" in text


async def test_nothing_found_is_said_in_a_few_lines(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "_SPACING_S", 0.0)
    report = await research(ProductQuery(model="Zentrix QX-4812 Pro"), _read)
    lines = render(report).splitlines()
    assert lines[1] == "No offer for Zentrix QX-4812 Pro at the stores read."
    assert len(lines) <= 8


async def test_a_bot_check_page_with_http_200_is_a_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "_SPACING_S", 0.0)

    async def read(target: ReadTarget) -> Document:
        url = target.url
        title = "Robot or human?" if "bestbuy.com" in url else "Results"
        return ProductPage(url=url, final_url=url, status="ok", title=title, fetched_at=AT)

    report = await research(ProductQuery(model="Sony WH-1000XM6"), read)
    assert ("bestbuy", "refused") in {(c.source, c.status) for c in report.coverage}
