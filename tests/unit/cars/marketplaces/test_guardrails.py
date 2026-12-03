"""Regressions where a plausible card or redirect could produce the wrong claim."""

from decimal import Decimal

from tests.unit.cars.marketplaces.fixtures import (
    AUTO,
    AUTO_INDEX,
    AUTOLIST,
    LIST_VIN,
    TRUE,
    VIN,
    parse,
    values,
)

from hearth.offers.cars.contracts import CarQuery, Report
from hearth.offers.cars.registry import providers
from hearth.offers.cars.render import render


def test_no_pairing_with_detached_markdown_link_or_neighbour_card() -> None:
    batch = parse(
        "autotrader",
        AUTO_INDEX,
        f"""
## 2020 Toyota Camry LE
$24,123
- [View details](/cars-for-sale/vehicle/999)

## [2019 Toyota Camry SE]({AUTO})
Used
Lynnwood, WA
""",
    )
    (row,) = batch.rows
    assert values(row, "ask_usd") == []
    assert values(row, "listing_url") == [AUTO]
    assert "1 card(s) unbound" in batch.coverage[0].reason


def test_monthly_payments_warranty_intervals_and_savings_are_separate() -> None:
    batch = parse(
        "autotrader",
        AUTO,
        """
# Used 2019 Toyota Camry SE
Monthly payment
$399
Down payment: $2,000
Save $1,000
Mileage: 35,112

## Dealer Description
This listing comes with 100,000 miles of warranty coverage.
""",
    )
    (row,) = batch.rows
    assert values(row, "ask_usd") == values(row, "drop_usd") == []
    assert values(row, "miles") == [35112]


def test_explicit_prices_keep_exact_cents_and_labelled_drop() -> None:
    batch = parse(
        "autotrader",
        AUTO,
        """
# Used 2019 Toyota Camry SE
Current price: $22,800.25
Previous price: $23,150.50
Estimated payment
$399
""",
    )
    (row,) = batch.rows
    assert values(row, "ask_usd") == [Decimal("22800.25")]
    assert values(row, "prior_ask_usd") == [Decimal("23150.50")]
    (drop,) = [claim for claim in row.claims if claim.field == "drop_usd"]
    assert drop.value == Decimal("350.25")
    assert len(drop.refs) == 2 and drop.refs[0] != drop.refs[1]


def test_sold_detail_never_becomes_active_and_recommendation_is_not_subject() -> None:
    for markdown in (
        "# Used 2019 Toyota Camry SE\nPrice: $22,807\n## This vehicle has been sold.",
        "# This vehicle has been sold.\n## Similar vehicles\n# Used 2019 Toyota Camry SE\n$22,807",
    ):
        batch = parse("autotrader", AUTO, markdown)
        assert not batch.rows
        assert batch.coverage[0].status == "empty"


def test_shipping_distance_on_its_own_line_stays_unverified() -> None:
    batch = parse(
        "truecar",
        TRUE,
        f"""
Search ZIP: 98101
## [2019 Toyota Camry SE](/used-cars-for-sale/listing/{VIN}/2019-toyota-camry/)
Miami, FL
Delivery to Seattle, WA
22 mi away
""",
    )
    (row,) = batch.rows
    assert values(row, "location") == ["Miami, FL"]
    assert values(row, "distance_mi") == values(row, "origin_zip") == []


def test_conflicting_sponsored_copies_do_not_pick_a_cash_ask() -> None:
    batch = parse(
        "autotrader",
        AUTO_INDEX,
        f"""
### [Used 2019 Toyota Camry SE]({AUTO}) · Sponsored
$22,807
### [Used 2019 Toyota Camry SE]({AUTO})
$26,807
""",
    )
    assert not batch.rows
    assert "conflicting" in batch.coverage[0].reason


def test_autolist_requires_a_public_make_label_in_its_fragment() -> None:
    p = next(p for p in providers() if p.key == "autolist")
    fragment = f"make_models[Toyota][]=Camry&makes[]=Toyota&vin={LIST_VIN}"
    assert p.matches(AUTOLIST + "#" + fragment)
    assert not p.matches(AUTOLIST + "#" + fragment.replace("[Toyota]", "[Synthetic-Handle]"))


def test_http_200_walls_and_subscription_preview_stop_parsing() -> None:
    body = "# Used 2019 Toyota Camry SE\nPrice: $22,807"
    password = parse("autotrader", AUTO, "# Please verify that you are a human\n" + body)
    paywall = parse("autotrader", AUTO, body, diagnostics={"warnings": ("possible_paywall",)})
    for result, status in ((password, "refused"), (paywall, "paywall")):
        assert not result.rows and not result.followups
        assert result.coverage[0].status == status


def test_redirected_detail_must_still_name_the_requested_listing() -> None:
    batch = parse(
        "autotrader",
        AUTO,
        "# Used 2019 Toyota Camry LE\nPrice: $14,100",
        final_url=AUTO.replace("800000101", "999"),
    )
    assert not batch.rows
    assert batch.coverage[0].status == "partial"
    assert batch.coverage[0].url == AUTO


def test_price_terms_render_on_the_attributed_ask_line() -> None:
    q = CarQuery(kind="history", vin=VIN)
    (row,) = parse(
        "autotrader",
        AUTO,
        """
# Used 2019 Toyota Camry SE
Price: $22,807
Good Price
Price includes $200 dealer fee. Tax and license excluded.
""",
        q=q,
    ).rows
    report = Report(rows=(row,), coverage=(), eligible=1, shown=1, excluded=(), sources=row.refs)
    ask = next(line for line in render(report, q).splitlines() if "Advertised ask" in line)
    assert "Good Price" in ask
    assert "Price includes $200 dealer fee" in ask
    assert "Tax and license excluded" in ask
