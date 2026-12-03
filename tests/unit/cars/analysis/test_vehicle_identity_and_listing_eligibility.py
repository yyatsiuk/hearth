"""Vehicle identity, listing status, mileage limits and asking prices."""

from datetime import UTC, datetime

from hearth.offers.cars.analysis import analyze
from hearth.offers.cars.analysis.selection import miles_match
from hearth.offers.cars.contracts import Batch, CarQuery, Claim, ReadTarget, Ref, Row
from hearth.offers.cars.marketplaces.provider import InventoryProvider
from hearth.offers.cars.marketplaces.structured import InventoryDocument
from hearth.offers.cars.source_reads import _result

_VIN = "000TEST023X000341"
_FIRST = "https://www.autotrader.com/cars-for-sale/vehicle/410001"
_SECOND = "https://www.autotrader.com/cars-for-sale/vehicle/410002"
_INDEX = "https://www.autotrader.com/cars-for-sale/toyota/camry/seattle-wa?zip=98101"
_NOW = datetime(2026, 11, 25, tzinfo=UTC)


def _car(url: str, make: str, model: str, year: int, *, observed_at: str | None = None) -> Row:
    key = f"autotrader/{url.rsplit('/', 1)[-1]}"
    ref = Ref(source="autotrader", url=observed_at or url, read_at=_NOW, locator=key)
    return Row(
        key=key,
        kind="listing",
        refs=(ref,),
        claims=(
            *(
                Claim(field=k, value=v, unit=None, refs=(ref,))
                for k, v in (
                    ("vin", _VIN),
                    ("year", year),
                    ("make", make),
                    ("model", model),
                    ("listing_url", url),
                )
            ),
            Claim(field="ask_usd", value=18731, unit="USD", refs=(ref,)),
        ),
    )


def test_empty_first_history_url_does_not_select_only_companion() -> None:
    q = CarQuery(kind="history", topic="listing", urls=(_FIRST, _SECOND))
    companion = _car(_SECOND, "Mercedes-Benz", "C-Class", 2019)
    result = analyze(q, (Batch(rows=(companion,), coverage=()),))
    assert result.rows == ()


def test_checksum_valid_vin_does_not_join_conflicting_models() -> None:
    q = CarQuery(kind="compare", urls=(_FIRST, _SECOND))
    accord = _car(_FIRST, "Honda", "Accord", 2003)
    camry = _car(_SECOND, "Toyota", "Camry", 2019)
    result = analyze(q, (Batch(rows=(accord, camry), coverage=()),))
    assert result.eligible == 2
    assert {r.key for r in result.rows} == {accord.key, camry.key}


def test_visible_sold_card_cannot_be_resurrected_by_json_ld() -> None:
    q = CarQuery(kind="listings", make="Toyota", model="Camry")
    target = ReadTarget(source="autotrader", url=_INDEX, role="inventory")
    structured = _car(_FIRST, "Toyota", "Camry", 2020, observed_at=_INDEX)
    active = _car(_SECOND, "Toyota", "Camry", 2020, observed_at=_INDEX)
    doc = InventoryDocument(
        url=_INDEX,
        final_url=_INDEX,
        status="ok",
        fetched_at=_NOW,
        markdown=(
            "# Used Toyota Camry for Sale\n\n"
            f"## [Used 2020 Toyota Camry]({_FIRST})\n\nSold\n\n"
            f"## [Used 2020 Toyota Camry]({_SECOND})\n\n$18,731"
        ),
        inventory=(structured, active),
    )
    result = _result(q, InventoryProvider("autotrader"), target, doc)
    assert [r.key for r in result.rows] == [active.key]


def test_rollover_odometer_cannot_satisfy_maximum_mileage() -> None:
    row = _car(_FIRST, "Honda", "Accord", 2003)
    row = row.model_copy(
        update={
            "claims": (
                *row.claims,
                Claim(
                    field="miles",
                    value=12345,
                    unit="mi",
                    refs=row.refs,
                    qualifier="12,345 mi (Exceeds Mechanical Limits)",
                ),
            ),
        }
    )
    assert not miles_match(row, (None, 20000))


def test_us_card_uses_bare_ask_only_in_price_position() -> None:
    q = CarQuery(kind="listings", make="Toyota", model="Camry")
    target = ReadTarget(source="autotrader", url=_INDEX, role="inventory")
    doc = InventoryDocument(
        url=_INDEX,
        final_url=_INDEX,
        status="ok",
        fetched_at=_NOW,
        inventory=(),
        markdown=f"# Used Toyota Camrys\n\n## [2020 Toyota Camry]({_FIRST})\n"
        "58K mi\n26,429\nGreat Price\nDealer Fees Included\n"
        f"\n## [2020 Toyota Camry]({_SECOND})\n58K mi\n26,429\nStock number",
    )
    first, second = _result(q, InventoryProvider("autotrader"), target, doc).rows
    assert [(c.value, c.qualifier) for c in first.claims if c.field == "ask_usd"] == [
        (26429, "USD assumed from the platform")
    ]
    assert all(c.field != "ask_usd" for c in second.claims)
