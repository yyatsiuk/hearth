"""Each store's row parse on a small synthetic page."""

import json
from datetime import UTC, datetime
from decimal import Decimal

from hearth.offers.products.contracts import Card, ProductPage
from hearth.offers.products.product_page import refine
from hearth.offers.products.query import ProductQuery
from hearth.offers.products.shops import SHOPS
from hearth.offers.products.variants import condition_exclusion, missing_feature, variant

AT = datetime(2026, 11, 26, tzinfo=UTC)


def _page(
    key: str, cards: tuple[Card, ...] = (), state: tuple[str, ...] = (), md: str = ""
) -> ProductPage:
    url = f"https://{SHOPS[key].host}/search?q=sony"
    return ProductPage(
        url=url, final_url=url, status="ok", fetched_at=AT, cards=cards, state=state, markdown=md
    )


def _walmart_item(
    item_id: str, name: str, lines: list[tuple[str, str]], **extra: object
) -> dict[str, object]:
    return {
        "__typename": "Product",
        "usItemId": item_id,
        "name": name,
        "canonicalUrl": f"/ip/item/{item_id}?classType=REGULAR",
        "sellerName": "Example Seller LLC",
        "conditionV2": {"code": 1},
        "availabilityStatusV2": {"display": "In stock"},
        "priceInfo": {
            "priceDetails": {
                "currency": "USD",
                "priceLines": [
                    {"lineType": kind, "values": [{"key": "PRICE", "value": value}]}
                    for kind, value in lines
                ],
            }
        },
        "badges": {"groupsV2": []},
        **extra,
    }


def test_walmart_reads_its_page_state() -> None:
    items = [
        _walmart_item(
            "101",
            "Sony WH-1000XM6 Headphones, Black",
            [("DISCOUNTED_PRICE", "348.00"), ("COMPARISON", "449.99")],
            sellerName="Walmart.com",
        ),
        _walmart_item(
            "102",
            "Restored Sony WH-1000XM6 Headphones - Blue",
            [("CURRENT_PRICE", "266.39")],
            conditionV2={"code": 5},
        ),
        _walmart_item("101", "Sony WH-1000XM6 Headphones, Black", [("CURRENT_PRICE", "348.00")]),
    ]
    data = {
        "props": {
            "pageProps": {"initialData": {"searchResult": {"itemStacks": [{"items": items}]}}}
        }
    }
    rows = SHOPS["walmart"].parse(_page("walmart", state=(json.dumps(data),)))
    assert [r.item_id for r in rows] == ["101", "102"]
    first, second = rows
    assert (first.price, first.regular, first.sale, first.sold_by) == (
        Decimal("348.00"),
        Decimal("449.99"),
        True,
        "store",
    )
    assert first.url == "https://www.walmart.com/ip/item/101?classType=REGULAR"
    assert (second.condition, second.sold_by, second.sale) == (
        "refurbished",
        "marketplace seller",
        False,
    )
    assert "Example Seller" not in second.model_dump_json()


def test_bestbuy_card_sale_and_comparable_value() -> None:
    card = Card(
        href="https://www.bestbuy.com/product/sony-wh-1000xm6-black/J7XSRH5RCF",
        texts=(
            "Sony",
            "- WH-1000XM6- Headphones - Black",
            "$348.00",
            "Save $110",
            "Comp. Value:",
            "$458.00",
            "Pick up",
            "tomorrow",
            "Get it",
            "tomorrow",
            "•",
            "FREE",
        ),
        labels=(
            "Front. Sony - WH-1000XM6- Headphones - Black.",
            "Sony - WH-1000XM6- Headphones - Black",
        ),
    )
    (row,) = SHOPS["bestbuy"].parse(_page("bestbuy", (card,)))
    assert row.title == "Sony - WH-1000XM6- Headphones - Black"
    assert (row.price, row.regular, row.regular_label, row.sale) == (
        Decimal("348.00"),
        Decimal("458.00"),
        "comp. value",
        True,
    )
    assert row.shipping == "free shipping"
    assert row.stock is None  # Pickup is for a store the caller did not name.


def test_target_card_reg_price_and_brand_piece() -> None:
    card = Card(
        href="/p/sony-headphones/-/A-94760871?preselect=94649372",
        texts=(
            "$349.99",
            "reg",
            "$458.99 - $459.99",
            "Sale",
            "Sony",
            "WH-1000XM6 Wireless Headphones",
            "4.4",
            "Only 2 left",
            "at Springfield Mall",
            "Shipping",
            "arrives Sun, Nov 29",
        ),
        labels=("Sony WH-1000XM6 Wireless Headphones",),
    )
    (row,) = SHOPS["target"].parse(_page("target", (card,)))
    assert (row.price, row.regular, row.regular_label, row.sale) == (
        Decimal("349.99"),
        Decimal("458.99"),
        "reg",
        True,
    )
    assert row.url == "https://www.target.com/p/sony-headphones/-/A-94760871?preselect=94649372"
    assert row.item_id == "94760871"


def test_newegg_split_price_condition_and_sale_end() -> None:
    card = Card(
        href="https://www.newegg.com/p/0TH-000U-00KD3",
        texts=(
            "Compare",
            "Refurbished",
            "SONY WH1000XM6/B Headphone (BT)",
            "Limited time offer, ends 12/07",
            "$",
            "295",
            ".99",
            "Free Shipping",
        ),
        labels=("SONY WH1000XM6/B Headphone (BT)",),
    )
    (row,) = SHOPS["newegg"].parse(_page("newegg", (card,)))
    assert (row.price, row.condition, row.sale_end, row.shipping) == (
        Decimal("295.99"),
        "refurbished",
        "12/07",
        "free shipping",
    )


def test_bhphoto_struck_regular_price_and_part_number() -> None:
    card = Card(
        href="/c/product/1894980-REG/sony_wh1000xm6_b.html",
        texts=(
            "Sony WH-1000XM6 Headphones (Black)",
            "BH #",
            "SOWH1000XM6B",
            "MFR # WH1000XM6/B",
            "~~$458.00~~",
            "$348",
            "00",
            "Holiday Savings",
            "$110.00",
            "In Stock",
            "Free Delivery",
            ":",
            "Mon, Nov 30",
        ),
        labels=("Sony WH-1000XM6 Headphones (Black)",),
    )
    (row,) = SHOPS["bhphoto"].parse(_page("bhphoto", (card,)))
    assert (row.price, row.regular, row.sale, row.stock) == (
        Decimal("348.00"),
        Decimal("458.00"),
        True,
        "In Stock",
    )
    assert ("mpn", "WH1000XM6/B") in row.ids


def test_bing_card_names_its_merchant() -> None:
    card = Card(
        href="/shop/productdetails?q=sony&goid=320308325121&FORM=SHPPDP",
        texts=(
            "SALE",
            "Sony WH-1000XM6 Noise-Cancelin…",
            "$348.00",
            "$458.00",
            "B",
            "B&H Photo-Video-Pro A",
        ),
        labels=(
            "Sony WH-1000XM6 Noise-Canceling Headphones (Platinum Silver)",
            "Sony WH-1000XM6 Noise-Cancelin…",
        ),
    )
    (row,) = SHOPS["bing"].parse(_page("bing", (card,)))
    assert (row.store, row.via, row.source) == ("B&H Photo", "Bing Shopping", "bing")
    assert (row.price, row.regular, row.sale) == (Decimal("348.00"), Decimal("458.00"), True)
    assert row.title.endswith("(Platinum Silver)")
    assert row.url == "https://www.bing.com/shop/productdetails?goid=320308325121"


def test_bhphoto_used_from_link_is_not_the_offers_condition() -> None:
    card = Card(
        href="/c/product/1913000-REG/apple_airpods_pro_3.html",
        texts=(
            "Apple AirPods Pro 3",
            "~~$249.99~~",
            "$199",
            "99",
            "In Stock",
            "Used",
            "from",
            "$163.95",
        ),
        labels=("Apple AirPods Pro 3",),
    )
    (row,) = SHOPS["bhphoto"].parse(_page("bhphoto", (card,)))
    assert (row.price, row.condition) == (Decimal("199.99"), None)


def test_product_page_title_settles_the_preselected_colour() -> None:
    card = Card(
        href="/p/sony-headphones/-/A-94760871?preselect=94649372",
        texts=("$349.99", "Sony", "WH-1000XM6 Wireless Headphones"),
        labels=("Sony WH-1000XM6 Wireless Headphones",),
    )
    (row,) = SHOPS["target"].parse(_page("target", (card,)))
    q = ProductQuery(model="Sony WH-1000XM6", features=("black",))
    assert missing_feature(q, row, variant(q, row)) == "black"
    url = "https://www.target.com/p/sony-headphones/-/A-94760871?preselect=94649372"
    title = "Sony WH-1000XM6 Wireless Noise-Canceling Headphones - Black : Target"
    page = ProductPage(
        url=url,
        final_url=url,
        status="ok",
        fetched_at=AT,
        title=title,
        markdown=f"# {title.removesuffix(' : Target')}\n\n$379.99\n\nWhen purchased online",
    )
    settled = refine(row, page)
    assert missing_feature(q, settled, variant(q, settled)) is None
    assert settled.price == Decimal("379.99") and settled.ref.url == url


def test_stock_says_a_store_was_named_and_never_which() -> None:
    # The store a stock line names is the one the page chose for the reader (own_place.py).
    card = Card(
        href="/p/sony-headphones/-/A-94760871",
        texts=("$349.99", "Sony", "WH-1000XM6 Headphones", "Only 2 left", "at Springfield Mall"),
        labels=("Sony WH-1000XM6 Headphones",),
    )
    (row,) = SHOPS["target"].parse(_page("target", (card,)))
    assert (row.stock, row.stock_where) == ("Only 2 left", "[the reader's own store is withheld]")


def test_walmart_data_and_text_that_disagree_on_stock_are_both_said() -> None:
    item = _walmart_item("101", "Sony WH-1000XM6 Headphones, Black", [("CURRENT_PRICE", "348.00")])
    data = {
        "props": {
            "pageProps": {"initialData": {"searchResult": {"itemStacks": [{"items": [item]}]}}}
        }
    }
    card = Card(href="/ip/item/101", texts=("$348.00", "Out of stock"), labels=())
    (row,) = SHOPS["walmart"].parse(_page("walmart", (card,), state=(json.dumps(data),)))
    assert row.stock == 'In stock in the page data; "Out of stock" in the page text'


def test_a_card_title_is_its_link_name_not_a_longer_image_description() -> None:
    card = Card(
        href="/p/roku-65-select/-/A-1001",
        texts=("$349.99", "Roku", 'Roku 65" Select Series 4K QLED HDR Smart Roku TV'),
        labels=(
            'Roku 65" Select Series 4K QLED HDR Smart Roku TV',
            "A wall-mounted smart TV displaying a Roku interface with app icons like Netflix",
        ),
    )
    (row,) = SHOPS["target"].parse(_page("target", (card,)))
    assert row.title == 'Roku 65" Select Series 4K QLED HDR Smart Roku TV'


def _bestbuy_state(bsin: str, sku: str, classification: str) -> str:
    product = {
        "__typename": "Product",
        "skuId": sku,
        "bsin": bsin,
        "bsinProduct": {
            "products": [
                {
                    "skuId": sku,
                    "seller": {"classification": classification},
                    "condition": {"type": "open_box"},
                },
                {"skuId": "999", "seller": {"classification": "1P"}, "condition": {"type": "new"}},
            ]
        },
    }
    event = {
        "value": {
            "data": {"documents": [{"__typename": "SearchDetailedProduct", "product": product}]}
        }
    }
    body = json.dumps({"rehydrate": {}, "events": [event]}).replace(
        '"rehydrate": {}', '"x": undefined'
    )
    return f'(window[Symbol.for("ApolloSSRDataTransport")] ??= []).push({body})'


def test_each_store_says_who_sells_the_offer_from_its_own_field() -> None:
    bb_card = Card(
        href="https://www.bestbuy.com/product/switch-2-choose-your-game-bundle/J7GSL57WQR",
        texts=("Switch 2: Choose Your Game Bundle", "$638.43"),
        labels=("Switch 2: Choose Your Game Bundle",),
    )
    state = (_bestbuy_state("J7GSL57WQR", "12912071", "3P"),)
    (bb,) = SHOPS["bestbuy"].parse(_page("bestbuy", (bb_card,), state=state))
    newegg_state = "window.__initialState__ = " + json.dumps(
        {
            "Products": [
                {
                    "ItemCell": {
                        "Item": "78-966-017",
                        "Description": {"Title": "Nintendo Switch 2 System"},
                        "FinalPrice": 499.99,
                        "Seller": {"SellerId": "", "SellerName": None},
                    }
                },
                {
                    "ItemCell": {
                        "Item": "9SIDEMOM3R3206",
                        "ParentItem": "3BJ-0075-00003",
                        "Description": {"Title": "Abourt Switch 2 Dock for Nintendo Switch 2"},
                        "FinalPrice": 499.99,
                        "Seller": {"SellerId": "DEMO", "SellerName": "Example Shop"},
                    }
                },
            ]
        }
    )
    cards = tuple(
        Card(href=f"https://www.newegg.com/p/{key}", texts=(name, "$499.99"), labels=(name,))
        for key, name in (
            ("N82E16878966017", "Nintendo Switch 2 System"),
            ("3BJ-0075-00003?Item=9SIDEMOM3R3206", "Abourt Switch 2 Dock for Nintendo Switch 2"),
        )
    )
    own, other = SHOPS["newegg"].parse(_page("newegg", cards, state=(newegg_state,)))
    bing = tuple(
        Card(
            href=f"/shop/productdetails?goid={i}",
            texts=("Nintendo Switch 2 System", "$499.99", merchant),
            labels=("Nintendo Switch 2 System",),
        )
        for i, merchant in enumerate(("eBay US", "Crutchfield", "Walmart"), start=1)
    )
    sellers = [r.sold_by for r in SHOPS["bing"].parse(_page("bing", bing))]
    assert bb.condition == "open box"
    assert (bb.sold_by, own.sold_by, other.sold_by) == (
        "marketplace seller",
        "store",
        "marketplace seller",
    )
    assert sellers == ["marketplace seller", "store", None]
    assert "Example Shop" not in other.model_dump_json()


def test_walmart_without_a_seller_field_says_nothing() -> None:
    item = _walmart_item("101", "Sony WH-1000XM6 Headphones", [("CURRENT_PRICE", "348.00")])
    item.pop("sellerName")
    data = {
        "props": {
            "pageProps": {"initialData": {"searchResult": {"itemStacks": [{"items": [item]}]}}}
        }
    }
    (row,) = SHOPS["walmart"].parse(_page("walmart", state=(json.dumps(data),)))
    assert row.sold_by is None


def test_new_condition_filter_applies_only_to_the_listed_newegg_item_and_price() -> None:
    name = "Lumen Whisper LX-5000 - Black"
    cell = {
        "Item": "TESTSELLER12",
        "ParentItem": "0AA-000B-00CD1",
        "Description": {"Title": name},
        "FinalPrice": 215,
        "Seller": {"SellerName": "Example Outlet"},
    }
    cards = tuple(
        Card(href=f"/p/0AA-000B-00CD1?Item={item}", labels=(name,), texts=(name, price))
        for item, price in (("TESTSELLER12", "$215.00"), ("ANOTHERITEM", "$99.00"))
    )
    for selected in (False, True):
        data = {
            "PropertyList": [
                {"Name": "Condition", "Children": [{"Name": "New", "Selected": selected}]}
            ],
            "Products": [
                {"ItemCell": {**cell, "Item": "OTHERSELLER", "Seller": {"SellerName": "Newegg"}}},
                {"ItemCell": cell},
            ],
        }
        page = _page("newegg", cards, state=("window.__initialState__ = " + json.dumps(data),))
        same, other = SHOPS["newegg"].parse(page)
        assert same.condition == ("new" if selected else None)
        assert same.sold_by == "marketplace seller"
        assert other.condition is None


def test_withdrawn_retail_listing_overrides_the_old_structured_new_price() -> None:
    name = "Lumen LX-4100 - Black"
    path = "/c/product/41001-REG/lumen_lx4100.html"
    card = Card(href=path, texts=(name, "$230.00"), labels=(name,))
    (row,) = SHOPS["bhphoto"].parse(_page("bhphoto", (card,)))
    product = {
        "@type": "Product",
        "name": name,
        "offers": {
            "@type": "Offer",
            "priceCurrency": "USD",
            "price": 230,
            "availability": "https://schema.org/InStock",
            "itemCondition": "https://schema.org/NewCondition",
        },
    }
    notice = "Discontinued\n\nThis item is only available in our used inventory."
    page = ProductPage(
        url=row.url,
        final_url=row.url,
        title=name,
        status="ok",
        fetched_at=AT,
        markdown=f"# {name}\n\n{notice}",
        state=(json.dumps(product),),
    )
    assert refine(row, page).stock == "Discontinued"
    related = page.model_copy(update={"markdown": f"# {name}\n\n## Other items\n\n{notice}"})
    assert refine(row, related).stock == "In stock"


def test_bestbuy_explicit_sku_selects_its_own_market_and_seller() -> None:
    code = "J7GSL57WQR"
    name = "Lumen Whisper 2"
    state = _bestbuy_state(code, "12912071", "3P")
    link = f"https://www.bestbuy.com/product/lumen/{code}/sku/999"
    card = Card(href=link, texts=(name, "$199.00"), labels=(name,))
    (row,) = SHOPS["bestbuy"].parse(_page("bestbuy", (card,), state=(state,)))
    assert (row.condition, row.sold_by) == ("new", "store")
    conflict = card.model_copy(update={"texts": (name, "$199.00", "Sold by Example Outlet")})
    (row,) = SHOPS["bestbuy"].parse(_page("bestbuy", (conflict,), state=(state,)))
    assert row.condition is None and row.sold_by == "marketplace seller"

    explicit_store = card.model_copy(
        update={
            "texts": (name, "$199.00", "Sold by Best Buy"),
            "href": link.replace("/sku/999", "/sku/12912071"),
        }
    )
    (conflicted,) = SHOPS["bestbuy"].parse(_page("bestbuy", (explicit_store,), state=(state,)))
    assert conflicted.condition is None and conflicted.sold_by != "store"


def test_newegg_parent_cannot_lend_its_seller_to_another_price() -> None:
    name = "Lumen LX Wireless"
    item = "8AB-1000-00001"
    cell = {
        "ParentItem": item,
        "Item": "TESTITEM",
        "Seller": {"SellerName": "Newegg"},
        "Description": {"Title": name},
        "FinalPrice": 215,
    }
    card = Card(href="/p/" + item, labels=(name,), texts=(name, "$99.00"))
    page = _page(
        "newegg",
        (card,),
        state=("window.__initialState__ = " + json.dumps({"Products": [{"ItemCell": cell}]}),),
    )
    assert SHOPS["newegg"].parse(page)[0].sold_by is None


def test_first_party_walmart_condition_must_be_absent_to_default_to_new() -> None:
    items = [
        _walmart_item(
            str(i),
            "Lumen Whisper 3",
            [("CURRENT_PRICE", "129")],
            sellerName="Walmart.com",
            conditionV2={"code": code},
        )
        for i, code in enumerate(("5", True, 90, None), 120)
    ]
    data = {
        "props": {
            "pageProps": {"initialData": {"searchResult": {"itemStacks": [{"items": items}]}}}
        }
    }
    rows = SHOPS["walmart"].parse(_page("walmart", state=(json.dumps(data),)))
    assert [condition_exclusion("new", r) is None for r in rows] == [False, False, False, True]
