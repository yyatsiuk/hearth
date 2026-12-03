"""A focused read of a product page carries the facts a buyer asks for, before passages."""

from hearth.answers.passages.select import select

_PREFIX = (
    "**Product** Spirit E-310 Gas Grill\n\n- **Price** USD 499.00\n\n"
    "- **Availability** In stock (InStock)\n\n- **Brand** Weber\n\n- **Rating** 4.6\n\n"
    "*Product facts from JSON-LD.*\n\n"
)
_CAROUSEL = "\n\n".join(
    f"- [Grill cover {n} $39.00](https://example.com/p/{n})\n\n  $39.00 · Was $49.00\n\n"
    "  Shipping, arrives Sat, Nov 28"
    for n in range(6)
)
_SPECS = "\n\n".join(
    f"## Specification {n}\n\n" + f"The grill's burner tube {n} is made of stainless steel. " * 12
    for n in range(12)
)


def _page(buy_box: str) -> str:
    return (
        f"{_PREFIX}# Spirit E-310 Gas Grill\n\nModel #1500788\n\n{buy_box}\n\n"
        f"## Customers also viewed\n\n{_CAROUSEL}\n\n{_SPECS}"
    )


_BUY_BOX = (
    "$499.00\n\nTHIS ITEM IS OUT OF STOCK\n\nWe'll notify you once this item is back in stock\n\n"
    "Sold and shipped by Lowe's\n\nAdd In-Home Assembly\n\n+$179.00\n\n"
    "Available only with Delivery\n\nGet it by Sun, November 29"
)


def test_a_focused_product_reply_starts_with_the_buyers_facts() -> None:
    # lowes.com and homedepot.com Weber pages, 2026-11-26: with a question, the price, the
    # out-of-stock banner, the seller and the assembly lines were skipped.
    page = _page(_BUY_BOX)
    text = select(page, "model number delivery fee", 4000).text
    facts = text.partition("\n\n# ")[0]
    for line in (
        "USD 499.00",
        "$499.00",
        "THIS ITEM IS OUT OF STOCK",
        "Sold and shipped by Lowe's",
        "Add In-Home Assembly",
        "+$179.00",
        "Get it by Sun, November 29",
    ):
        assert line in facts
    assert "Shipping, arrives Sat, Nov 28" not in facts and "Grill cover" not in facts
    assert len([line for line in facts.splitlines() if line.strip()]) <= 16
    assert "Model #1500788" in text


def test_a_record_and_page_text_that_disagree_on_stock_are_both_shown() -> None:
    text = select(_page(_BUY_BOX), "price", 4000).text
    assert "In stock (InStock)" in text and "THIS ITEM IS OUT OF STOCK" in text
    assert "Availability is stated two ways" in text
    calm = select(_page(_BUY_BOX.replace("THIS ITEM IS OUT OF STOCK", "In stock")), "price", 4000)
    assert "stated two ways" not in calm.text


def test_questions_read_the_products_fields_or_its_own_answer() -> None:
    detail = (
        "## Specifications\n\n- Model number: J9\n- Place of origin: Estonia\n"
        "- Finish: Brushed\n\n## Frequently asked\n\nWhat is the minimum order quantity?\n\n"
        "Our minimum is 120 pieces.\n\nWhat is the production lead time?\n\n"
        "Allow thirty days for assembly.\n\n## Other recommendations\n\n"
        "- [Miniature set](https://example.org/mini)\n\nMOQ: 3 pieces"
    )
    page = _PREFIX + detail
    for query, needles in (
        ("model number place of origin", ("Model number: J9", "Place of origin: Estonia")),
        ("minimum order quantity", ("What is the minimum order quantity?", "120 pieces")),
        ("lead time", ("What is the production lead time?", "thirty days")),
    ):
        answer = select(page, query, 30_000)
        assert all(needle in answer.text for needle in needles)
        assert "MOQ: 3 pieces" not in answer.text
        assert not answer.absent

    table = "## Lead time\n\n| Lots | Days |\n| --- | --- |\n| 1-4 | 12 |\n\n"
    answer = select(_PREFIX + table + detail, "lead time", 30_000)
    assert "| 1-4 | 12 |" in answer.text and "MOQ: 3 pieces" not in answer.text
    assert not answer.absent

    assert "What is the production lead time?" in answer.text and "thirty days" in answer.text


def test_recommendations_cannot_supply_the_primary_products_field() -> None:
    page = (
        _PREFIX + "## Specifications\n\nLead time: 30 days\n\n"
        "## Other recommendations\n\n### Spare cap\n\nLead time: 2 days"
    )
    answer = select(page, "lead time", 10000)
    assert "Lead time: 30 days" in answer.text and "2 days" not in answer.text
