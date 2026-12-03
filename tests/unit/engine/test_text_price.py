"""The product facts never deny a price that the text under them shows (text_price.py)."""

import json
from datetime import UTC, datetime

import pytest

from hearth.engine.direct.client import RawResource
from hearth.engine.document.assemble import from_snapshot
from hearth.engine.extract.product.text_price import amounts
from hearth.engine.http_first.extract import layout_free_snapshot
from hearth.models import Document, ScrapeOptions

URL = "https://shop.example-forum.com/pens/travel-pen-a100/"
DENIAL = "No identifiable price on this page."
UNVERIFIED = "None in the page's product data; prices in the text below are not verified"
ABOUT = (
    "<p>" + "A pocket pen with a steel nib, ten centimetres closed, for every day. " * 6 + "</p>"
)
OG = '<meta property="og:type" content="product"><meta property="og:title" content="Travel pen">'


def read(head: str, body: str) -> Document:
    markup = f"<html><head><title>Travel pen</title>{head}</head><body>{body}</body></html>"
    raw = RawResource(URL, URL, 200, {}, markup.encode(), datetime.now(UTC))
    return from_snapshot(layout_free_snapshot(raw), ScrapeOptions())


def facts(document: Document) -> str:
    return document.markdown.partition("*Product facts from")[0]


def other_item(price: str = "") -> str:
    """A declared product that is not this page's (its address differs): data left unused."""
    offer = {"offers": {"price": price, "priceCurrency": "EUR"}} if price else {}
    data = {"@type": "Product", "name": "Travel pen", "url": "/pens/other-pen-b200/", **offer}
    return f'<script type="application/ld+json">{json.dumps(data)}</script>'


@pytest.mark.parametrize(
    ("body", "price"),
    [
        pytest.param(
            "<main><h1>Travel pen</h1><p>Polished</p><ul><li>Steel nib M</li></ul>"
            f"<p>Quantity</p><form><span>69,50 €</span><span>incl. VAT</span></form>{ABOUT}</main>",
            "69,50 €",
            id="european-amount-under-the-heading",
        ),
        pytest.param(
            "<main><form><h1>Travel pen</h1><div class='current-price-container'>"
            f"386,00 EUR</div><button>Add</button></form>{ABOUT}</main>",
            "386,00 EUR",
            id="buy-form-beside-the-heading",
        ),
        pytest.param(
            f"<main><h1>Travel pen</h1><div><span>3 235 грн/пог.м</span></div>{ABOUT}</main>",
            "3 235 грн/пог.м",
            id="unit-kept",
        ),
        pytest.param(
            f"<main><h1>Travel pen</h1><p>ab 12,90 €</p>{ABOUT}</main>",
            "ab 12,90 €",
            id="qualifier-kept",
        ),
        pytest.param(
            f"<main><h1>Travel pen</h1><p><s>79,00 €</s></p><p>69,50 €</p>{ABOUT}</main>",
            "69,50 €",
            id="struck-price-not-counted",
        ),
        pytest.param(
            "<header><p>Cart 0,00 €</p></header>"
            f"<main><h1>Travel pen</h1><p>£36.95</p><p>Shipping £3.95</p>{ABOUT}</main>",
            "£36.95",
            id="empty-cart-and-shipping-cost-not-counted",
        ),
    ],
)
def test_the_one_amount_beside_the_heading_is_the_price_read_from_the_text(
    body: str, price: str
) -> None:
    document = read(OG, body)
    shown = facts(document)
    assert f"- **Price** {price} (read from the page text)" in shown
    assert DENIAL not in document.markdown and UNVERIFIED not in document.markdown
    assert "product_price_missing" not in document.diagnostics.warnings
    assert document.meta["product_source"].endswith("page text")


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(
            f"<main><h1>Travel pen</h1><p>186,18 zł</p><p>229,00 zł</p>{ABOUT}</main>",
            id="two-amounts-not-chosen-between",
        ),
        pytest.param(
            f"<main><h1>Travel pen</h1>{ABOUT}<h2>Also bought</h2>"
            "<ul><li><a href='/ink'>Ink, 4,50 €</a></li><li>Ink cartridges 4,50 €</li></ul></main>",
            id="amounts-only-under-another-heading",
        ),
        pytest.param(
            f"<main><h1>Travel pen</h1><p>Versand ab 4,90 €</p>{ABOUT}</main>",
            id="shipping-cost-only",
        ),
    ],
)
def test_amounts_in_the_text_that_are_not_the_items_are_called_unverified(body: str) -> None:
    for head in (OG, OG + other_item()):
        document = read(head, body)
        assert f"- **Price** {UNVERIFIED}" in facts(document)
        assert DENIAL not in document.markdown
        assert "product_price_missing" in document.diagnostics.warnings


def test_with_no_amount_in_the_text_the_page_still_says_it_has_no_price() -> None:
    document = read(OG + other_item(), f"<main><h1>Travel pen</h1>{ABOUT}</main>")
    assert f"- **Price** {DENIAL}" in facts(document)
    assert "product_price_missing" in document.diagnostics.warnings


def test_a_declared_price_is_unchanged_and_the_text_is_not_read_for_it() -> None:
    data = {
        "@type": "Product",
        "name": "Travel pen",
        "offers": {"price": "69.50", "priceCurrency": "EUR"},
    }
    head = f'<script type="application/ld+json">{json.dumps(data)}</script>'
    document = read(head, f"<main><h1>Travel pen</h1><p>69,50 €</p>{ABOUT}</main>")
    shown = facts(document)
    assert "- **Price** EUR 69.50\n" in shown + "\n" and "read from the page text" not in shown
    assert document.meta["product_source"] == "JSON-LD"


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("69,50 €", ["69,50 €"]),
        ("1.299,00 zł", ["1.299,00 zł"]),
        ("R$ 155,00", ["R$ 155,00"]),
        ("4,950円〜", ["4,950円〜"]),
        ("Warenkorb 0,00 €", []),
        ("--,-- €", []),
        ("HRC 59, Artikelnummer 68071", []),
        ("Price 23.00 USD, was 29.00 USD", ["23.00 USD", "29.00 USD"]),
        ("Preis: 69,50 € inkl. MwSt., zzgl. Versandkosten", ["69,50 €"]),
    ],
)
def test_amounts_are_read_as_written(text: str, found: list[str]) -> None:
    assert [amount.shown for amount in amounts(text)] == found


def declared(price: str, currency: str = "UAH") -> str:
    data = {
        "@type": "Product",
        "name": "Travel pen",
        "offers": {"price": price, "priceCurrency": currency},
    }
    return f'<script type="application/ld+json">{json.dumps(data)}</script>'


@pytest.mark.parametrize(
    ("head", "shown", "line"),
    [
        pytest.param(
            declared("3235.00"),
            "<div><span>3 235 ₴/пог.м</span></div>",
            "UAH 3235.00/пог.м",
            id="per-running-metre",
        ),
        pytest.param(
            declared("4.20", "EUR"),
            "<p>4,20 € per 100 g</p>",
            "EUR 4.20 per 100 g",
            id="per-weight",
        ),
        pytest.param(declared("12.90", "EUR"), "<p>ab 12,90 €</p>", "ab EUR 12.90", id="from"),
    ],
)
def test_a_declared_price_keeps_the_unit_printed_beside_it(
    head: str, shown: str, line: str
) -> None:
    document = read(head, f"<main><h1>Travel pen</h1>{shown}{ABOUT}</main>")

    assert f"- **Price** {line}\n" in facts(document)
    assert document.meta["product_source"] == "JSON-LD"


@pytest.mark.parametrize(
    "shown",
    [
        pytest.param("<p>3 235 ₴</p>", id="bare-amount"),
        pytest.param("<p>3 235 ₴</p><p>Grundpreis 1 617 ₴/кг</p>", id="unit-beside-another-amount"),
        pytest.param("<p>3 235 ₴/пог.м</p><p>3 235 ₴</p>", id="same-amount-bare-too"),
        pytest.param("<p>Ціна 3 235 ₴</p>", id="a-label-is-not-a-qualifier"),
    ],
)
def test_a_declared_price_without_text_beside_it_is_unchanged(shown: str) -> None:
    document = read(declared("3235.00"), f"<main><h1>Travel pen</h1>{shown}{ABOUT}</main>")

    assert "- **Price** UAH 3235.00\n" in facts(document)
