"""Only outstanding failed searches need owner-openable links in the listings text."""

from datetime import UTC, datetime

from tests.unit.cars.test_listing_view import _listing, _report

from hearth.offers.cars.contracts import CarQuery, Claim, Coverage, report_json
from hearth.offers.cars.render import render


def receipt(source: str, status: str, reason: str = "", *, path: str = "search") -> Coverage:
    return Coverage.model_validate(
        {
            "source": source,
            "url": f"https://{source}.example.org/{path}",
            "status": status,
            "reason": reason,
            "read_at": datetime(2026, 11, 25, tzinfo=UTC),
        }
    )


def test_groups_source_outcomes_and_names_the_refusal_even_on_an_empty_report() -> None:
    records = (
        receipt("lithia", "partial", "Read structured inventory and linked cards."),
        receipt("autotempest", "empty", "No usable listing rows in this read."),
        receipt("autotrader", "error", "Publisher returned an error page (HTTP 200)."),
        receipt("carmax", "refused", "Public source refused this read (HTTP 403)."),
    )
    q = CarQuery(kind="listings", limit=10)
    row = _listing("lithia", "x")
    report = _report(row).model_copy(update={"coverage": records})
    reply = render(report, q)
    assert "CarMax refused" in reply.splitlines()[0]
    assert "Cars · Lithia 1" in reply
    none = next(line for line in reply.splitlines() if line.startswith("None · "))
    assert "AutoTempest (no usable cards)" in none
    assert "Autotrader (publisher error)" in none
    assert records[2].url in none and records[3].url in reply
    assert records[0].url not in reply and records[1].url not in reply
    assert all(c.url in report_json(report) for c in records)
    assert (
        "CarMax refused"
        in render(_report().model_copy(update={"coverage": records}), q).splitlines()[0]
    )


def test_recovered_model_spelling_only_prints_the_working_source_count() -> None:
    records = (
        receipt("autotrader", "not_found", path="miss"),
        receipt("autotrader", "partial", path="inventory"),
    )
    report = _report(_listing("autotrader", "x")).model_copy(update={"coverage": records})
    reply = render(report, CarQuery(kind="listings"))
    assert "Cars · Autotrader 1" in reply
    assert all(c.url not in reply for c in records)
    assert "None ·" not in reply


def test_lithia_location_and_card_specific_delivery_in_the_reply() -> None:
    first = _listing("lithia", "locality-missing")
    delivered = _listing("carvana", "delivered", fulfillment="delivered")

    fee = Claim(field="delivery_fee_usd", value=499, unit="USD", refs=delivered.refs)
    delivered = delivered.model_copy(update={"claims": (*delivered.claims, fee)})
    reply = render(_report(first, delivered), CarQuery(kind="listings"))
    assert reply.count("Lithia: location not on the card") == 1
    assert "delivered" in next(s for s in reply.splitlines() if "[Carvana" in s)
    assert "$499 delivery" in reply


def test_omission_legend_does_not_repeat_aggregator_routes() -> None:
    rows = (
        _listing("autotempest", "a", origin_platform="CarGurus"),
        _listing("autotempest", "b", origin_platform="Cars.com"),
    )
    reply = render(_report(*rows), CarQuery(kind="listings"))
    assert reply.count("via AutoTempest") == 2


def test_multi_source_omissions_do_not_repeat_the_source_list() -> None:
    names = ("autotrader", "truecar", "lithia", "carvana")
    rows = tuple(_listing(name, str(i)) for i, name in enumerate(names))
    reply = render(_report(*rows), CarQuery(kind="listings"))
    omissions = next(line for line in reply.splitlines() if "not stated on every card" in line)
    assert "Autotrader, TrueCar, Lithia, Carvana" not in omissions
