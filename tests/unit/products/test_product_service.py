"""One product call over a fake reader: refusals, a settling product page, the reply."""

from datetime import UTC, datetime

import pytest

from hearth.models import BlockInfo, Document
from hearth.offers.cars.contracts import ReadTarget
from hearth.offers.products import service
from hearth.offers.products.contracts import Card, ProductPage
from hearth.offers.products.query import ProductQuery
from hearth.offers.products.render import render
from hearth.offers.products.service import research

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
        title = "Sony WH-1000XM6 Wireless Noise-Canceling Headphones - Black, Brand New : Target"
        return ProductPage(
            url=url,
            final_url=url,
            status="ok",
            title=title,
            fetched_at=AT,
            markdown=f"# {title.removesuffix(' : Target')}\n\n$349.99\n\nWhen purchased online",
        )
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
    assert f"1. $349.99 at Target · online price · new · seller not stated · <{ITEM}>" in text
    assert "Not stated on most rows: stock, shipping, seller." in text
    assert report.offers[0].not_stated == ("stock", "shipping", "sold_by")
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


async def test_a_second_wording_runs_at_the_stores_that_read_when_no_store_page_has_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service, "_SPACING_S", 0.0)
    asked: list[str] = []
    phone = "https://www.bestbuy.com/product/apple-iphone-17-256gb-black-unlocked/JCQ6HRFQ9X"
    card = Card(
        href=phone,
        texts=("Apple - iPhone 17 256GB (Unlocked) - Black", "$799.00", "New"),
        labels=("Apple - iPhone 17 256GB (Unlocked) - Black",),
    )

    async def read(target: ReadTarget) -> Document:
        url = target.url
        asked.append(url)
        if "walmart.com" in url:
            block = BlockInfo(kind="perimeterx", evidence="challenge", suggestion="")
            return Document(
                url=url,
                final_url=url,
                status="blocked",
                http_status=200,
                block=block,
                fetched_at=AT,
            )
        # Only the bare model's page at Best Buy lists the unlocked phone.
        cards = (card,) if "bestbuy.com" in url and "unlocked" not in url else ()
        return ProductPage(url=url, final_url=url, status="ok", cards=cards, fetched_at=AT)

    q = ProductQuery(model="Apple iPhone 17", features=("256GB", "unlocked"))
    report = await research(q, read)
    assert [(o.listing.store, str(o.listing.price)) for o in report.offers] == [
        ("Best Buy", "799.00")
    ]
    assert report.searched == ("Apple iPhone 17 256GB unlocked", "Apple iPhone 17")
    assert report.second_stores == 5
    assert sum("walmart.com" in url for url in asked) == 1  # A refusal is not asked again.
    first = render(report).splitlines()[0]
    assert first.endswith(
        'searched "Apple iPhone 17 256GB unlocked", then "Apple iPhone 17" at 5 stores:'
        " no store confirmed the first"
    )
    assert first.startswith("Apple iPhone 17 · 256GB · unlocked · new: 5 of 6 stores read;")


def test_the_location_note_names_the_chain_and_never_the_place() -> None:
    # The ZIP a store's page picks comes from the reader's network location: it is not
    # page content and must not reach a reply (2026-11-26). The reader withholds it from
    # the page, and the note still says which chain chose one.
    url = "https://www.target.com/s?searchTerm=headphones"
    marked = "Ship to \\[the reader's own place is withheld\\]\n"
    page = ProductPage(url=url, final_url=url, status="ok", markdown=marked, fetched_at=AT)
    target = ReadTarget(source="target", url=url, role="inventory")
    (note,) = service.notes(None, [(target, page, None)])  # type: ignore[list-item]
    assert "Target" in note and "the store and ZIP are not shown" in note


@pytest.mark.parametrize(
    ("code", "status", "word", "action"),
    [
        (429, "refused", "rate limit", "Wait, then read this public page again."),
        (407, "error", "proxy", None),
    ],
)
async def test_a_store_that_answers_429_or_407_is_a_wait_or_a_proxy_problem(
    monkeypatch: pytest.MonkeyPatch, code: int, status: str, word: str, action: str | None
) -> None:
    monkeypatch.setattr(service, "_SPACING_S", 0.0)

    async def read(target: ReadTarget) -> Document:
        url = target.url
        if "walmart.com" in url:
            block = BlockInfo(kind=f"http_{code}", evidence=f"HTTP {code}", suggestion="")
            return Document(
                url=url,
                final_url=url,
                status="blocked" if code == 429 else "error",
                http_status=code,
                block=block,
                fetched_at=AT,
            )
        return await _read(target)

    report = await research(ProductQuery(model="Sony WH-1000XM6", features=("black",)), read)
    (walmart,) = [c for c in report.coverage if c.source == "walmart"]
    assert walmart.status == status and word in walmart.reason.lower()
    assert walmart.human_action == action
