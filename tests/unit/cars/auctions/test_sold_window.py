"""Sold auction replies: the date window, title-word trims and after-auction sales."""

from datetime import UTC, datetime
from textwrap import dedent

from hearth.models import Document
from hearth.offers.cars.contracts import Batch, CarQuery, ReadTarget, Report
from hearth.offers.cars.registry import providers
from hearth.offers.cars.render import render

CAB = "https://carsandbids.com/past-auctions/"
AT = datetime(2026, 11, 26, 0, 47, tzinfo=UTC)
BODY = """
### [2003 BMW M3 Coupe 6-Speed](https://carsandbids.com/auctions/demo01aZ/2003-bmw-m3-coupe)
Sold for $31,500
11/16/26
Vehicle Location: Van Nuys, CA

### [2004 BMW M3 Convertible SMG](https://carsandbids.com/auctions/demo02aZ/2004-bmw-m3-convertible)
[Sold After for $22,000](https://carsandbids.com/auctions/demo02aZ/2004-bmw-m3-convertible)
11/25/26
Vehicle Location: Orlando, FL
"""


def _parse(q: CarQuery) -> Batch:
    provider = next(item for item in providers() if item.key == "cars_bids")
    target = ReadTarget(source="cars_bids", url=CAB, role="subject")
    doc = Document(
        url=CAB, final_url=CAB, status="ok", markdown=dedent(BODY).strip(), fetched_at=AT
    )
    return provider.parse(q, target, doc)


def _query(**extra: object) -> CarQuery:
    fields = {"kind": "listings", "market": "enthusiast", "state": "sold", "urls": (CAB,)}
    return CarQuery.model_validate({**fields, "make": "BMW", "model": "M3", **extra})


def test_an_auction_trim_selector_matches_words_in_the_lot_title() -> None:
    assert len(_parse(_query()).rows) == 2
    (row,) = _parse(_query(trim="6-Speed")).rows
    assert {c.field: c.value for c in row.claims}["sold_price_usd"] == 31500
    assert len(_parse(_query(trim="coupe 6-speed")).rows) == 1
    assert not _parse(_query(trim="Touring")).rows


def test_a_trim_word_no_lot_title_shows_says_so_and_counts_the_lots_without_it() -> None:
    # 2026-11-26: --trim E46 with years 2001:2006 returned 0 rows and no reason; neither
    # Cars & Bids nor Bring a Trailer prints the chassis code in its lot titles.
    batch = _parse(_query(trim="E46", years=(2001, 2006)))
    assert not batch.rows
    assert batch.coverage[0].reason == "No lot title shows E46; 2 lots match without it."
    assert "lot title" not in _parse(_query(trim="E46", years=(2010, 2012))).coverage[0].reason


def test_sold_reply_states_its_window_and_labels_an_after_auction_sale() -> None:
    q = _query()
    batch = _parse(q)
    report = Report(
        rows=batch.rows,
        coverage=batch.coverage,
        eligible=len(batch.rows),
        shown=len(batch.rows),
        excluded=(),
        sources=(),
    )
    text = render(report, q)
    assert "sold 2026-11-16 to 2026-11-25" in text.splitlines()[0]
    assert "Sold after the auction ended for $22,000" in text
    assert "Sold for $31,500" in text
    # The row keeps the body word its card title prints, not one taken from the address.
    assert "[2004 BMW M3 Convertible SMG]" in text
