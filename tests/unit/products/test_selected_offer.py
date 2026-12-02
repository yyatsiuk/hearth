"""A family card's low endpoint and a different SKU are not a selected offer."""

import json
from datetime import UTC, datetime

import pytest

from hearth.cars.contracts import ReadTarget
from hearth.products import service
from hearth.products.contracts import Card, ProductPage
from hearth.products.query import ProductQuery
from hearth.products.render import render
from hearth.products.shops import SHOPS

AT = datetime(2026, 12, 2, tzinfo=UTC)
ITEM = "https://www.target.com/p/lumen-cans/-/A-40001?preselect=40002"
NAME = "Lumen LX-4100 headphones"
Q = ProductQuery(model="Lumen LX-4100 Black")


def card(name: str, price: str, url: str = ITEM, *labels: str) -> Card:
    return Card(href=url, labels=(name,), texts=(price, name, *labels))


async def result(
    cards: tuple[Card, ...], detail: str = "", final: str = ITEM, *, state: tuple[str, ...] = ()
) -> str:
    async def read(target: ReadTarget) -> ProductPage:
        details = target.role == "detail"
        return ProductPage(
            url=target.url,
            final_url=final if details else target.url,
            fetched_at=AT,
            status="ok",
            cards=() if details else cards,
            markdown=detail if details else "",
            title=f"{NAME} - Black : Target" if details else "Search",
            state=state if details else (),
        )

    return render(await service.research(Q, read, shops={"target": SHOPS["target"]}))


async def test_range_needs_the_selected_items_own_price(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "_SPACING_S", 0)
    family = card(NAME, "$125.00 - $240.00")
    wrong = card(f"{NAME} - Silver", "$95.00", ITEM.replace("40001", "40012"))
    used = card(f"Restored {NAME} - Black", "$85.00", ITEM.replace("40001", "40013"))
    detail = (
        f"# {NAME} - Black\n\n[2 Questions]({ITEM})\n\n$240.00\n\nWhen purchased online\n"
        "\n---\n\n2 Year Protection Plan\n\n$12.00\n"
    )
    selected = {
        "@type": "Product",
        "sku": "40002",
        "name": f"{NAME} - Black",
        "itemCondition": "https://schema.org/NewCondition",
    }
    reply = await result((family, wrong, used), detail, state=(json.dumps(selected),))
    assert "lowest $240.00 at Target" in reply
    assert "online price" in reply
    for price in ("125.00", "95.00", "85.00", "12.00"):
        assert f"${price}" not in reply


@pytest.mark.parametrize(
    ("detail", "final"),
    [
        ("## Recommended\n\n$20.00\n\nWhen purchased online", ITEM),
        (f"# {NAME} - Black\n\n$225.00\n\nWhen purchased online", ITEM.replace("40002", "40003")),
        (f"# {NAME} - Black\n\n$225.00 - $250.00\n\nWhen purchased online", ITEM),
    ],
)
async def test_an_unresolved_range_never_becomes_the_sku_price(
    detail: str, final: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "_SPACING_S", 0)
    reply = await result((card(NAME, "$125.00 - $240.00"),), detail, final)
    assert "0 for this product" in reply and "lowest" not in reply


async def test_unavailable_and_unpriced_matching_cards_explain_a_store_zero() -> None:
    cards = (
        card(f"{NAME} Black", "$200.00", ITEM, "Out of stock"),
        card(f"{NAME} Black", "", ITEM.replace("40001", "40004"), "Discontinued"),
        card("Other LV-4100 Black", "", ITEM.replace("40001", "40005"), "Sold out"),
    )
    reply = await result(cards)
    assert "0 for this product" in reply and "lowest" not in reply
    assert "out of stock" in reply.lower() and "discontinued" in reply.lower()
    assert "sold out" not in reply.lower()


async def test_the_requested_pack_is_not_a_bundle_or_a_different_part() -> None:
    q = ProductQuery(model="Luma Pebble 4 pack ZZ4100/A")
    cards = tuple(
        card(f"Luma Pebble {n}-Pack {part}", price, ITEM.replace("40001", str(i)), "New")
        for i, (n, part, price) in enumerate(
            [(4, "ZZ4100/A", "$74.00"), (8, "ZZ4100/A", "$60.00"), (4, "ZZ4100/AB", "$50.00")],
            start=45000,
        )
    )

    async def read(target: ReadTarget) -> ProductPage:
        return ProductPage(
            url=target.url, final_url=target.url, status="ok", fetched_at=AT, cards=cards
        )

    reply = render(await service.research(q, read, shops={"target": SHOPS["target"]}))
    assert "1 for this product" in reply and "lowest $74.00" in reply


async def test_jacket_and_hooded_jacket_are_distinct_named_styles() -> None:
    name = "Lumen Ridge Insulated Jacket"
    cards = (
        card(name, "$190.00", ITEM, "New"),
        card(
            "Lumen Ridge Hooded Insulated Jacket", "$128.00", ITEM.replace("40001", "40004"), "New"
        ),
    )

    async def read(target: ReadTarget) -> ProductPage:
        return ProductPage(
            url=target.url, final_url=target.url, status="ok", fetched_at=AT, cards=cards
        )

    for model, price in [(name, "190.00"), ("Lumen Ridge Hooded Jacket", "128.00")]:
        reply = render(
            await service.research(
                ProductQuery(model=model), read, shops={"target": SHOPS["target"]}
            )
        )
        assert f"lowest ${price}" in reply and "1 for this product" in reply


@pytest.mark.parametrize(
    "detail",
    [
        f"# {NAME} - Black\n\nCurrently unavailable",
        f"# {NAME} - Black\n\n$230.00\n\nWhen purchased online\n\nOut of stock",
    ],
)
async def test_detail_never_borrows_a_family_cards_price_or_stock(
    detail: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "_SPACING_S", 0)
    reply = await result((card(NAME, "$125.00"),), detail)
    assert "lowest" not in reply and "0 for this product" in reply
    assert "unavailable" in reply.lower() or "out of stock" in reply.lower()


async def test_stock_at_one_store_does_not_withdraw_a_shippable_offer() -> None:
    reply = await result(
        (
            card(
                f"{NAME} Black",
                "$210.00",
                ITEM,
                "Out of stock",
                "at Example Store",
                "Free shipping",
                "New",
            ),
        )
    )
    assert "lowest $210.00" in reply and "free shipping" in reply


async def test_a_marketplace_condition_badge_overrides_an_unqualified_title() -> None:
    reply = await result(
        (
            card(
                f"{NAME} Black",
                "$80.00",
                ITEM,
                "Condition: Refurbished",
                "Sold & shipped by Example",
            ),
        )
    )
    assert "0 for this product" in reply and "lowest" not in reply
    assert "refurbished, open box or used" in reply


async def test_an_unmarked_store_price_is_not_a_new_price() -> None:
    reply = await result((card(f"{NAME} Black", "$129.00"),))
    assert "1 with no stated condition" in reply and "0 for this product" in reply
    assert "$129.00" not in reply


@pytest.mark.parametrize("multiple", [False, True])
async def test_a_different_priced_offer_cannot_supply_the_displayed_condition(
    multiple: bool,
) -> None:
    new = {
        "@type": "Offer",
        "priceCurrency": "USD",
        "price": 240,
        "itemCondition": "https://schema.org/NewCondition",
    }
    cheaper = {**new, "price": 129, "itemCondition": "https://schema.org/RefurbishedCondition"}
    selected = {
        "@type": "Product",
        "sku": "40002",
        "name": f"{NAME} - Black",
        "itemCondition": "https://schema.org/NewCondition",
        "offers": [new, cheaper] if multiple else new,
    }
    body = f"# {NAME} - Black\n\n$129.00\n\nWhen purchased online"
    reply = await result((card(NAME, "$125.00 - $240.00"),), body, state=(json.dumps(selected),))
    assert "$129.00" not in reply and "1 with no stated condition" in reply
