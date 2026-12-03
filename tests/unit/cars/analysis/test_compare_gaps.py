"""A compare names each address that gave no car, by its address, and why."""

from datetime import UTC, datetime

from hearth.offers.cars.analysis.subjects import Selector
from hearth.offers.cars.compare_gaps import CompareReport, compare_place, gap_lines, left_out
from hearth.offers.cars.contracts import CarQuery, Claim, Coverage, ReadTarget, Ref, Row

AUTO = "https://www.autotrader.com/cars-for-sale/vehicle/800000102"
GURUS = "https://www.cargurus.com/Cars/listing/800000202"
CARVANA = "https://www.carvana.com/vehicle/8000302"
SHOP = "https://www.cars.com/vehicledetail/00000000-0000-4000-8000-000000000401/"
INDEX = "https://www.autotempest.com/results?make=toyota&model=camry"
NOW = datetime(2026, 11, 26, 16, tzinfo=UTC)


def _selector(source: str, url: str, card_from: str | None = None) -> Selector:
    return Selector(ReadTarget(source=source, url=url, role="detail"), card_from=card_from)


def _coverage(source: str, url: str, status: str) -> Coverage:
    return Coverage.model_validate(
        {"source": source, "url": url, "read_at": NOW, "status": status, "reason": "x"}
    )


def _car(url: str, source: str = "autotrader", **fields: str) -> Row:
    ref = Ref(source=source, url=url, read_at=NOW, locator="vehicle listing")
    values = {"year": 2021, **fields}
    return Row(
        key=url,
        kind="listing",
        refs=(ref,),
        claims=tuple(Claim(field=k, value=v, unit=None, refs=(ref,)) for k, v in values.items()),
    )


def test_refused_and_unreadable_addresses_are_named_in_request_order() -> None:
    selectors = (_selector("autotrader", AUTO), _selector("cargurus", GURUS))
    coverage = (
        _coverage("autotrader", AUTO, "ok"),
        # Provider coverage reports the normalized address (no trailing slash, www host).
        _coverage("cargurus", GURUS + "/", "refused"),
        _coverage("carvana", CARVANA, "ok"),
    )
    gaps = left_out(
        (AUTO, SHOP, GURUS), selectors, (_car(AUTO), None), coverage, unreadable=(SHOP,)
    )
    assert [(gap.url, gap.reason) for gap in gaps] == [
        (SHOP, "hearth cannot read this address"),
        (GURUS, "the publisher refused the read"),
    ]


def test_a_read_page_without_one_car_and_an_unread_page_have_their_own_reasons() -> None:
    selectors = (
        _selector("autotrader", AUTO),
        _selector("carvana", CARVANA),
        _selector("cargurus", GURUS, card_from=INDEX),
    )
    coverage = (
        _coverage("autotrader", AUTO, "not_found"),
        _coverage("autotempest", INDEX, "ok"),
    )
    gaps = left_out((AUTO, CARVANA, GURUS), selectors, (None, None, None), coverage, ())
    assert [gap.reason for gap in gaps] == [
        "the listing is gone",
        "the page was not read",
        "the search page that listed it no longer shows it",
    ]


def test_every_resolved_address_is_kept() -> None:
    selectors = (_selector("autotrader", AUTO), _selector("carvana", CARVANA))
    coverage = (_coverage("autotrader", AUTO, "ok"), _coverage("carvana", CARVANA, "ok"))
    assert left_out((AUTO, CARVANA), selectors, (_car(AUTO), _car(CARVANA)), coverage, ()) == ()


def _report(rows: tuple[Row, ...], gaps: tuple[tuple[str, str], ...], asked: int) -> CompareReport:
    return CompareReport.model_validate(
        {
            "rows": rows,
            "coverage": (),
            "eligible": len(rows),
            "shown": len(rows),
            "excluded": (),
            "sources": (),
            "left_out": tuple({"url": url, "reason": reason} for url, reason in gaps),
            "requested": asked,
        }
    )


def test_lines_name_the_address_and_give_the_vin_advice() -> None:
    report = _report((_car(AUTO), _car(CARVANA)), ((GURUS, "the publisher refused the read"),), 3)
    assert gap_lines(report) == (
        f"Left out <{GURUS}> · the publisher refused the read. Give the car's VIN instead.",
    )


def test_fewer_than_two_cars_is_said_plainly() -> None:
    report = _report((_car(AUTO),), ((SHOP, "hearth cannot read this address"),), 2)
    lines = gap_lines(report)
    assert lines[0] == "A comparison needs at least two readable cars; these addresses gave 1."
    assert lines[1].startswith(f"Left out <{SHOP}>")
    assert gap_lines(_report((_car(AUTO), _car(CARVANA)), (), 2)) == ()


def test_without_a_place_the_first_listing_that_states_one_sets_it() -> None:
    q = CarQuery(kind="compare", urls=(AUTO, GURUS, CARVANA))
    rows = (
        _car(AUTO),
        None,
        _car(GURUS, "cargurus", location="Tacoma, WA"),
        _car(CARVANA, "carvana", location="Renton, WA"),
    )
    found = compare_place(q, rows)
    assert found.scope.zip == "98402" and found.scope.urls == q.urls
    assert (found.place, found.source) == ("Tacoma, WA (ZIP 98402)", "cargurus")
    zipped = compare_place(q, (_car(AUTO, location_zip="98101"), rows[2]))
    assert (zipped.scope.zip, zipped.place) == ("98101", "ZIP 98101")
    # The caller's place always wins; no listing place leaves the query without one.
    given = q.model_copy(update={"zip": "94103"})
    assert compare_place(given, rows).scope is given and compare_place(given, rows).place is None
    unknown = compare_place(q, (_car(AUTO, location="Nowhere, ZZ"), _car(CARVANA)))
    assert unknown.scope is q and unknown.place is None


def test_the_place_line_says_where_or_that_one_is_needed() -> None:
    cars = (_car(AUTO), _car(CARVANA))
    searched = _report(cars, (), 2).model_copy(
        update={"place": "Tacoma, WA (ZIP 98402)", "place_from": "cargurus"}
    )
    assert gap_lines(searched) == (
        "Comparables searched around Tacoma, WA (ZIP 98402), the place on the CarGurus listing.",
    )
    needed = _report(cars, (), 2).model_copy(update={"place_needed": True})
    assert gap_lines(needed) == (
        "No listing states a place; give a destination for a price position.",
    )
