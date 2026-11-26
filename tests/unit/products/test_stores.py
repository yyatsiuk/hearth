"""Each store's row parse on a small synthetic page."""

import json
from datetime import UTC, datetime
from decimal import Decimal

from hearth.products.contracts import Card, ProductPage
from hearth.products.product_page import refine
from hearth.products.query import ProductQuery
from hearth.products.shops import SHOPS
from hearth.products.variants import missing_feature, variant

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
            "at Tanforan",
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
    page = ProductPage(url=url, final_url=url, status="ok", fetched_at=AT, title=title)
    settled = refine(row, page)
    assert missing_feature(q, settled, variant(q, settled)) is None
    assert settled.price == row.price and "product page" in settled.ref.locator


def test_stock_names_the_store_the_page_chose() -> None:
    card = Card(
        href="/p/sony-headphones/-/A-94760871",
        texts=("$349.99", "Sony", "WH-1000XM6 Headphones", "Only 2 left", "at Tanforan"),
        labels=("Sony WH-1000XM6 Headphones",),
    )
    (row,) = SHOPS["target"].parse(_page("target", (card,)))
    assert (row.stock, row.stock_where) == ("Only 2 left", "Tanforan")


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
