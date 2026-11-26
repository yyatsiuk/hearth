"""The product kind through the real `offers` front door, with a fake store reader."""

from datetime import UTC, datetime

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from tests.support.reply_service import installed_replies

from hearth.cars.contracts import ReadTarget
from hearth.daemon import offer_products
from hearth.mcp_server import server
from hearth.models import Document
from hearth.products.contracts import Card, ProductPage

AT = datetime(2026, 11, 26, tzinfo=UTC)
ITEM = "https://www.bestbuy.com/product/sony-wh-1000xm6-black/J7XSRH5RCF"
CARD = Card(
    href=ITEM,
    texts=(
        "Sony - WH-1000XM6 Headphones - Black",
        "$348.00",
        "Save $110",
        "Comp. Value:",
        "$458.00",
    ),
    labels=("Sony - WH-1000XM6 Headphones - Black",),
)


class _Reader:
    def __init__(self, engine: object) -> None:
        self.engine = engine

    async def __call__(self, target: ReadTarget) -> Document:
        cards = (CARD,) if "bestbuy.com" in target.url else ()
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
    assert f"1. $348.00 at Best Buy · sale, comp. value $458.00 · <{ITEM}>" in text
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
