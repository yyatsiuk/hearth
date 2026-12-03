from datetime import UTC, datetime

import pytest

from hearth.models import Document
from hearth.offers.cars import history_report as module
from hearth.offers.cars.contracts import CarQuery, ReadTarget, Ref, Row
from hearth.offers.cars.enthusiast._lots import BIDCARS
from hearth.offers.cars.history.summary import vehicle_lines
from hearth.offers.cars.history_report import history_report, render_history
from hearth.offers.cars.inventory_hints import InventoryHint
from hearth.offers.cars.marketplaces import PROVIDERS
from hearth.offers.cars.official.common import claim

VIN = "1HGCM82653AZZ0001"
OTHER = "1HGCM82673AZZ0002"
DETAIL = "https://www.autotrader.com/cars-for-sale/vehicle/123456789"
INDEX = "https://www.autotrader.com/cars-for-sale/honda/accord/seattle-wa?zip=98101"
LOT = f"https://bid.cars/en/lot/1-12345678/2003-Honda-Accord-{VIN}"
READ_AT = datetime(2026, 11, 24, 18, tzinfo=UTC)
AUTOTRADER = next(p for p in PROVIDERS if p.key == "autotrader")


async def reply(pages):
    q = CarQuery(kind="history", urls=tuple(pages), vin=VIN)

    async def read(t):
        return Document(
            url=t.url, final_url=t.url, status="ok", markdown=pages[t.url], fetched_at=READ_AT
        )

    result = await history_report(q, read, families=(AUTOTRADER, BIDCARS))
    return render_history(result, q)


async def test_odometer_excludes_neighbouring_card():
    md = (
        f"## [Used 2003 Honda Accord]({DETAIL})\nVIN: {VIN}\n35,112 miles\n"
        "## [Used 2003 Honda Accord](/cars-for-sale/vehicle/112233445)\n"
        f"VIN: {OTHER}\n27,012 miles"
    )
    text = await reply({INDEX: md})
    assert "27,012" not in text and "Flag" not in text
    assert "Odometer · " in text and "35,112 mi" in text and "Autotrader 2026-11-24" in text


async def test_same_detail_readings_have_no_chronology():
    md = (
        f"# Used 2003 Honda Accord\nVIN: {VIN}\nMileage: 35,112 mi\n"
        "## Dealer description\nThis car has 27,012 miles."
    )
    text = await reply({DETAIL: md})
    assert "Flag" not in text
    line = next(line for line in text.splitlines() if line.startswith("Odometer"))
    assert "35,112 mi" in line and "27,012 mi" in line
    assert "listing field" in line and "dealer description" in line
    assert "Autotrader 2026-11-24" in line


@pytest.mark.parametrize(
    ("earlier", "later", "flag"),
    [(27012, 35112, False), (35112, 27012, True)],
    ids=["increasing", "decreasing"],
)
async def test_dated_odometer_readings(earlier, later, flag):
    # Present the newer listing first: source iteration order cannot establish a rollback.
    md = f"# Used 2003 Honda Accord\nVIN: {VIN}\nMileage: {later:,} mi"
    lot = (
        f"# 2003 Honda Accord\nVIN: {VIN}\nLot: 12345678\nAuction: Copart\n"
        f"Auction date: 2020-01-02\nOdometer: {earlier:,} mi"
    )
    text = await reply({DETAIL: md, LOT: lot})
    lines = [
        line
        for line in text.splitlines()
        if "odometer" in line.casefold()
        and (line.startswith("Flag") or line.startswith("Odometer"))
    ]
    assert len(lines) == 1
    line = lines[0]
    assert line.startswith("Flag" if flag else "Odometer")
    first, second = line.split(f"{later:,} mi", maxsplit=1)
    assert f"{earlier:,} mi" in first and "Bid.Cars 2020-01-02" in first
    assert "Autotrader 2026-11-24" in second


def test_publisher_mileage_note_alone_is_not_a_verified_drop():
    ref = Ref(source="cars_bids", url="https://example.com/lot", locator="Lot 1", read_at=READ_AT)
    row = Row(
        key="lot-1",
        kind="lot",
        refs=(ref,),
        claims=(claim(ref, "vin", VIN), claim(ref, "mileage_inconsistency_month", "2026-06")),
    )
    observations = vehicle_lines((row,), VIN)
    assert not any(c.field == "red_flag" for c in observations)
    assert any("2026-06" in str(c.value) for c in observations)


@pytest.mark.parametrize(
    ("sale_day", "dealer_note"),
    [
        ("2020-01-02", "## Dealer description\nThis car has 27,012 miles."),
        ("2027-01-02", ""),
    ],
    ids=["ambiguous-endpoint", "future-lot-date"],
)
async def test_odometer_drop_requires_unambiguous_past_readings(sale_day, dealer_note):
    detail = f"# Used 2003 Honda Accord\nVIN: {VIN}\nMileage: 35,112 mi\n{dealer_note}"
    lot = (
        f"# 2003 Honda Accord\nVIN: {VIN}\nLot: 12345678\nAuction: Copart\n"
        f"Auction date: {sale_day}\nOdometer: 30,000 mi"
    )
    text = await reply({DETAIL: detail, LOT: lot})
    assert "Odometer decreased" not in text
    if dealer_note:
        assert all(amount in text for amount in ("30,000 mi", "27,012 mi", "35,112 mi"))
    else:
        assert "Auction past:" not in text


@pytest.mark.parametrize("echo_on_subject", [False, True])
async def test_vin_in_requested_url_needs_confirmation_on_subject(echo_on_subject):
    url = f"https://www.truecar.com/used-cars-for-sale/listing/{VIN}/2003-honda-accord/"
    md = "# Used 2003 Honda Accord\nMileage: 35,112 mi"
    if echo_on_subject:
        md += f"\nVIN: {VIN}"
    md += f"\n## Similar vehicles\n## Used 2003 Honda Accord\nVIN: {VIN}\n27,012 miles"

    async def read(t):
        assert t.url == url
        return Document(url=url, final_url=url, status="ok", markdown=md, fetched_at=READ_AT)

    q = CarQuery(kind="history", urls=(url,), vin=VIN)
    report = await history_report(
        q, read, families=tuple(p for p in PROVIDERS if p.key == "truecar")
    )
    text = render_history(report, q)
    assert ("35,112 mi" in text) == echo_on_subject
    assert "27,012 mi" not in text


@pytest.mark.parametrize(("time", "ended"), [("8:00 PM PST", False), ("9:00 AM PST", True)])
async def test_same_day_lot_time_must_have_passed(time, ended):
    md = (
        f"# 2003 Honda Accord\nVIN: {VIN}\nLot: 12345678\nAuction: Copart\n"
        f"Auction date: 2026-11-24 {time}\nOdometer: 30,000 mi"
    )
    text = await reply({LOT: md})
    assert ("Auction past:" in text) == ended
    assert ("30,000 mi" in text) == ended


async def test_a_remembered_card_never_replaces_reading_the_listing_itself(monkeypatch):
    hint = InventoryHint(
        ReadTarget(source="autotrader", url=INDEX, role="inventory"), "Honda", "Accord", 2003, None
    )
    monkeypatch.setattr(module, "inventory_hint", lambda url: hint if url == DETAIL else None)
    pages = {
        DETAIL: f"# Used 2003 Honda Accord EX\n$4,995\n35,112 mi\n## Vehicle History Report\n"
        f"- Single Owner\n- Safety Recall\n## More from the seller\nStock#: A1|VIN: {VIN}\n",
        INDEX: f"## [Used 2003 Honda Accord]({DETAIL})\nVIN: {VIN}\n$4,995\n35,112 miles\n",
    }
    asked: list[str] = []

    async def read(t):
        assert t.url in pages, t.url
        asked.append(t.url)
        return Document(
            url=t.url, final_url=t.url, status="ok", markdown=pages[t.url], fetched_at=READ_AT
        )

    q = CarQuery(kind="history", urls=(DETAIL,))
    result = await module.history_report(q, read, families=(AUTOTRADER,))
    assert DETAIL in asked
    assert "owners 1 · badge Safety Recall" in render_history(result, q)


def test_a_model_spelled_without_its_hyphen_is_the_decoded_model():
    # Autotrader's "F150" and the VIN decode's "F-150" name one vehicle (2026-11-26).
    ref = Ref(source="autotrader", url=DETAIL, read_at=READ_AT, locator="detail")

    def car(make: str, model: str, year: int = 2021) -> Row:
        fields = {"year": year, "make": make, "model": model}
        claims = tuple(claim(ref, k, v) for k, v in fields.items())
        return Row(key="car", kind="listing", refs=(ref,), claims=claims)

    assert module._same_model(car("Ford", "F150"), car("FORD", "F-150"))
    assert not module._same_model(car("Ford", "F150"), car("FORD", "F-250"))
    assert not module._same_model(car("Ford", "F150", 2020), car("FORD", "F-150"))
