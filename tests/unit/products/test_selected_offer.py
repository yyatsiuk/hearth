"""A family card's low endpoint and a different SKU are not a selected offer."""

import json
from datetime import UTC, datetime

import pytest

from hearth.offers.cars.contracts import ReadTarget
from hearth.offers.products import service
from hearth.offers.products.contracts import Card, ProductPage
from hearth.offers.products.product_page import refine
from hearth.offers.products.query import ProductQuery
from hearth.offers.products.render import render
from hearth.offers.products.shops import SHOPS
from hearth.offers.products.target_price import store_holds
from hearth.offers.products.variants import condition_exclusion

AT = datetime(2026, 12, 2, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _no_real_publisher_gap(monkeypatch: pytest.MonkeyPatch) -> None:
    """A detail read of the same store waits 3 s (products/service.py). The assertions
    are about which price is the selected offer."""
    monkeypatch.setattr(service, "_SPACING_S", 0.0)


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
    assert "$240.00 at Target" in reply and "seller not stated" in reply and "lowest" not in reply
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
        card(
            f"Luma Pebble {n}-Pack {part}",
            price,
            ITEM.replace("40001", str(i)),
            "New",
            "Sold by Target",
        )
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
        card(name, "$190.00", ITEM, "New", "Sold by Target"),
        card(
            "Lumen Ridge Hooded Insulated Jacket",
            "$128.00",
            ITEM.replace("40001", "40004"),
            "New",
            "Sold by Target",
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
                "Sold by Target",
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
    assert "1 for this product (1 unconfirmed)" in reply and "lowest" not in reply
    assert "$129.00 at Target" in reply and "condition and seller not stated" in reply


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
    assert "lowest" not in reply
    if multiple:
        assert "$129.00" not in reply and "refurbished, open box or used" in reply
    else:
        assert "$129.00" in reply and "condition and seller not stated" in reply


@pytest.mark.parametrize("seller", ["Target", "Example Merchant"])
async def test_only_first_party_stock_can_default_to_new(seller: str) -> None:
    selected = {
        "@type": "Product",
        "sku": "40002",
        "name": f"{NAME} - Black",
        "offers": {
            "@type": "Offer",
            "price": 180,
            "priceCurrency": "USD",
            "seller": {"name": seller},
        },
    }
    reply = await result((card(NAME, "$140.00 - $180.00"),), state=(json.dumps(selected),))
    if seller == "Target":
        assert "lowest $180.00 at Target" in reply
        assert "condition not stated; sold by the store" in reply
    else:
        assert "1 for this product (1 unconfirmed)" in reply and "marketplace seller" in reply


async def test_store_default_never_admits_an_unknown_seller_or_older_model() -> None:
    replies = [
        await result(
            (card(f"{NAME} Black", "$160.00", ITEM, "Sold and shipped by Example Market"),)
        ),
        await result((card("Lumen LX-2100 Black", "$130.00", ITEM, "Sold by Target"),)),
    ]
    assert "1 for this product (1 unconfirmed)" in replies[0] and "lowest" not in replies[0]
    assert "0 for this product" in replies[1]


async def test_a_stated_damaged_condition_is_never_defaulted_to_new() -> None:
    selected = {
        "@type": "Product",
        "sku": "40002",
        "name": f"{NAME} - Black",
        "offers": {
            "@type": "Offer",
            "price": 180,
            "priceCurrency": "USD",
            "seller": {"name": "Target"},
            "itemCondition": "https://schema.org/DamagedCondition",
        },
    }
    reply = await result((card(NAME, "$140.00 - $180.00"),), state=(json.dumps(selected),))
    assert "0 for this product" in reply and "unrecognized condition" in reply


@pytest.mark.parametrize(
    ("terms", "card_labels"),
    [
        ([("UsedCondition", "InStock"), ("RefurbishedCondition", "InStock")], ()),
        ([("NewCondition", "OutOfStock"), ("UsedCondition", "OutOfStock")], ()),
        ([("NewCondition", "OutOfStock"), ("UsedCondition", "InStock")], ()),
        ([], ("Out of stock",)),
        ([], ("Condition: Refurbished", "Sold and shipped by Example Market")),
    ],
)
async def test_non_new_or_unavailable_selected_prices_cannot_be_leads(
    terms: list[tuple[str, str]], card_labels: tuple[str, ...]
) -> None:
    title = f"{NAME} - Black"
    data = {
        "@type": "Product",
        "sku": "40002",
        "name": title,
        "offers": [
            {
                "@type": "Offer",
                "priceCurrency": "USD",
                "price": 129,
                "itemCondition": condition,
                "availability": stock,
            }
            for condition, stock in terms
        ],
    }
    reply = await result(
        (card(title, "$129.00", ITEM, *card_labels),),
        f"# {title}\n\n$129.00\n\nWhen purchased online",
        state=(json.dumps(data),),
    )
    assert "$129.00" not in reply


async def test_store_selling_a_like_new_item_cannot_supply_a_new_price() -> None:
    reply = await result(
        (card(f"{NAME} Black", "$160.00", ITEM, "Sold by Target", "Condition: Like New"),)
    )
    assert "0 for this product" in reply and "$160.00" not in reply


def test_target_store_hold_belongs_to_the_selected_item_and_respects_a_seller_byline() -> None:

    def module(sku: str, active: bool) -> dict[str, object]:
        product = {"tcin": sku, "item": {"eligibility_rules": {"hold": {"is_active": active}}}}
        return {"module_data": {"data": {"product": product}}}

    def state(*modules: dict[str, object]) -> tuple[str, ...]:
        query = {"state": {"data": {"data": {"data_source_modules": modules}}}}
        return (json.dumps({"props": {"dehydratedState": {"queries": [query]}}}),)

    assert store_holds(state(module("40002", True)), "40002")
    assert not store_holds(state(module("40003", True)), "40002")
    assert not store_holds(state(module("40002", True), module("40002", False)), "40002")
    page = ProductPage(
        url=ITEM,
        final_url=ITEM,
        status="ok",
        fetched_at=AT,
        cards=(card(f"{NAME} - Black", "$170.00"),),
        target_store_item="40002",
        title=f"{NAME} - Black : Target",
    )
    (row,) = SHOPS["target"].parse(page)
    for byline in ("", "Sold by Example Merchant", "Sold & shipped by Example Merchant"):
        md = (
            f"# {NAME} - Black\n\nRarely returned\n\n$170.00 reg $250.00\n\n"
            f"$80 off ends today\n\nWhen purchased online\n\n{byline}"
        )
        selected = refine(row, page.model_copy(update={"markdown": md}))
        assert (condition_exclusion("new", selected) is None) == (not byline)
        assert condition_exclusion("used", selected)
