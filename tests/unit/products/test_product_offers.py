"""The product kind through the real `offers` front door, with a fake store reader."""

from datetime import UTC, datetime

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from tests.support.reply_service import installed_replies

from hearth.daemon import offer_products
from hearth.mcp.server import server
from hearth.models import Document
from hearth.offers.cars.contracts import ReadTarget
from hearth.offers.products.contracts import Card, ProductPage

AT = datetime(2026, 11, 26, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _no_real_publisher_gap(monkeypatch: pytest.MonkeyPatch) -> None:
    """The offers door spaces each store by 3 s. This file checks the reply text."""
    monkeypatch.setattr("hearth.offers.products.service._SPACING_S", 0.0)
    monkeypatch.setattr("hearth.daemon.offer_reads._SPACING_S", 0.0)


ITEM = "https://www.bestbuy.com/product/sony-wh-1000xm6-black/J7XSRH5RCF"
CARD = Card(
    href=ITEM,
    texts=(
        "Sony - WH-1000XM6 Headphones - Black",
        "$348.00",
        "New",
        "Save $110",
        "Comp. Value:",
        "$458.00",
    ),
    labels=("Sony - WH-1000XM6 Headphones - Black",),
)
TV_ITEM = "https://www.bestbuy.com/product/lg-65-class-c5-series-oled/JJGRF87Q6W"
TV = Card(
    href=TV_ITEM,
    texts=("LG - 65 inch Class C5 Series OLED 4K UHD Smart webOS TV", "$1,299.99", "New"),
    labels=("LG - 65 inch Class C5 Series OLED 4K UHD Smart webOS TV",),
)


class _Reader:
    def __init__(self, engine: object) -> None:
        self.engine = engine

    async def __call__(self, target: ReadTarget) -> Document:
        cards = ((TV if "OLED" in target.url else CARD),) if "bestbuy.com" in target.url else ()
        url = target.url
        return ProductPage(url=url, final_url=url, status="ok", cards=cards, fetched_at=AT)


async def test_product_goes_through_offers(monkeypatch: pytest.MonkeyPatch) -> None:
    installed_replies(monkeypatch)
    monkeypatch.setattr(offer_products, "ProductReader", _Reader)
    reply = await server.call_tool(
        "offers", {"kind": "product", "model": "Sony WH-1000XM6", "features": ["black"]}
    )
    text = reply.content[0].text
    assert "1 for this product at 1 store" in text
    assert (
        f"1. $348.00 at Best Buy · sale, comp. value $458.00 · new · seller not stated · <{ITEM}>"
        in text
    )
    with pytest.raises(ToolError, match="product needs model"):
        await server.call_tool("offers", {"kind": "product", "features": ["black"]})
    with pytest.raises(ToolError, match="product takes new or used"):
        await server.call_tool(
            "offers", {"kind": "product", "model": "Sony WH-1000XM6", "market": "salvage"}
        )
    with pytest.raises(ToolError, match="does not take start"):
        await server.call_tool(
            "offers", {"kind": "product", "model": "Sony WH-1000XM6", "start": "2026-12-01"}
        )


async def test_a_kind_of_product_goes_through_offers_by_query(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    installed_replies(monkeypatch)
    monkeypatch.setattr(offer_products, "ProductReader", _Reader)
    asked = {"kind": "product", "query": "65 inch OLED TV", "features": ["OLED"]}
    reply = await server.call_tool("offers", asked | {"max_price": 1500})
    text = reply.content[0].text
    assert "1 with every feature, 1 distinct products" in text
    assert "$1,299.99 at Best Buy" in text and TV_ITEM in text
    # A price ceiling under the only offer leaves nothing, said plainly.
    reply = await server.call_tool("offers", asked | {"max_price": 900})
    assert "0 distinct products" in reply.content[0].text
    with pytest.raises(ToolError, match=r"model .* or query .*, not both"):
        await server.call_tool("offers", asked | {"model": "LG C5"})
