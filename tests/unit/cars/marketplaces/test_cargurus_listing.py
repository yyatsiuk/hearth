"""A CarGurus listing address is read like other detail pages: the head is the subject."""

from tests.unit.cars.marketplaces.fixtures import STAMP, VIN, parse, values

from hearth.offers.cars.contracts import CarQuery
from hearth.offers.cars.registry import providers

LISTING = "https://www.cargurus.com/Cars/listing/111222333"
OTHER = "https://www.autotrader.com/cars-for-sale/vehicle/800000101"
# A synthetic page shaped like the public listing head on 2026-11-26, then its similar cars.
PAGE = f"""
# 2019 Toyota Camry SE FWD

$18,450

52,310 miles

VIN: {VIN}

Great Deal

Example Motors

Renton, WA

Contact the dealer to check availability and more.

[View full listing details](https://www.cargurus.com/details/111222333?pid=view_vdp_listing_btn)

### Similar cars to consider

- [2021 Toyota Camry LE FWD41,000 milesGood Deal$19,999Price includes feesKent, WA](https://www.cargurus.com/details/111222334?pid=directVDPSimilarListing)
- [2019 Toyota Camry SE25,000 milesGreat Deal$17,000Price includes feesTacoma, WA](https://www.cargurus.com/details/111222335?pid=directVDPSimilarListing)
"""


def test_listing_head_is_the_only_subject() -> None:
    q = CarQuery(kind="compare", urls=(LISTING, OTHER))
    batch = parse("cargurus", LISTING, PAGE, q=q)
    (row,) = batch.rows
    assert row.key == "cargurus/111222333"
    assert values(row, "year") == [2019]
    assert values(row, "make") == ["Toyota"]
    assert values(row, "model") == ["Camry"]
    assert str(values(row, "trim")[0]).startswith("SE")
    assert values(row, "vin") == [VIN]
    assert values(row, "ask_usd") == [18450]
    assert values(row, "miles") == [52310]
    assert values(row, "location") == ["Renton, WA"]
    assert values(row, "listing_url") == [LISTING]
    assert row.refs[0].read_at == STAMP
    assert batch.coverage[0].status == "ok"
    # Nothing from the similar cars, and no dealer name on the row.
    text = row.model_dump_json()
    assert "19999" not in text and "17000" not in text and "Example Motors" not in text


def test_other_cargurus_paths_keep_their_rule() -> None:
    gurus = next(p for p in providers() if p.key == "cargurus")
    assert gurus.matches(LISTING)
    assert gurus.matches(LISTING + "?zip=98101")
    for url in (
        LISTING + "/photos",
        "https://www.cargurus.com/Cars/listing/abc",
        "https://www.cargurus.com/Cars/listing/111222333?sourceContext=x",
        "https://www.cargurus.com/Cars/inventorylisting/mySaved.action",
        "https://www.cargurus.com/research/price-trends",
    ):
        assert not gurus.matches(url), url
