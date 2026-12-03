"""Synthetic CarEdge scenarios. Values change between periods, scopes and pages."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from hearth.offers.cars.contracts import Batch, CarQuery, Ref
from hearth.offers.cars.guides.caredge import caredge


def read(path: str, text: str) -> Batch:
    url = f"https://caredge.com/toyota/camry/{path}"
    ref = Ref(source="caredge", url=url, read_at=datetime(2026, 6, 3, tzinfo=UTC), locator="model")
    return caredge(CarQuery(kind="value", make="Toyota", model="Camry"), ref, text)


def test_model_forecast_and_chart_assumptions_exclude_calculator_inputs() -> None:
    result = read(
        "depreciation",
        """# Toyota Camry Depreciation
A Toyota Camry will depreciate 28% after 5 years and have a 5 year resale value of $21,600.
These projections assume good condition, averaging 12,400 miles per year.
The selling price when new is $30,000.

## Depreciation calculator
Purchase price: $99,999. Expected driving: 3,000 miles per year.
Projected 5 year resale value: $90,000.

## Comparing other models
A Toyota Corolla will depreciate 50% after 5 years and have a 5 year resale value of $10,000.
""",
    )
    (row,) = result.rows
    values = {c.field: c.value for c in row.claims}
    assert (
        values.items()
        >= {
            "age_years": 5,
            "depreciation_pct": 28,
            "resale_usd": 21600,
            "baseline_usd": 30000,
            "annual_miles": 12400,
            "condition": "good",
        }.items()
    )
    assert [c.value for c in row.claims if c.field == "resale_usd"] == [21600]
    assert all(c.refs[0].url == row.refs[0].url and c.refs[0].locator for c in row.claims)


def test_cost_breakdown_uses_its_own_period_miles_and_driver_assumptions() -> None:
    result = read(
        "costs",
        """# Toyota Camry Cost to Own
The average cost to own a Toyota Camry for 5 years is $23,006.50.
## 5-Year Cost Breakdown
| Category | 5-Year Cost |
|---|---:|
| Fuel | $5,111 |
| Maintenance and Repairs | $1,200.50 |
| Interest | $2,500 |
| Insurance | $6,195 |
| Depreciation | $8,000 |

### Assumptions
Driving 15,600 miles per year, with good credit and a 15% down payment.
The driver is 42 years old.

## Depreciation Calculator
Assumes 13,400 miles per year and excellent credit with 30% down.
""",
    )
    (row,) = result.rows
    values = {c.field: c.value for c in row.claims}
    assert (
        values.items()
        >= {
            "age_years": 5,
            "five_year_total_usd": Decimal("23006.50"),
            "depreciation_usd": 8000,
            "insurance_usd": 6195,
            "interest_usd": 2500,
            "fuel_usd": 5111,
            "maintenance_usd": Decimal("1200.50"),
            "annual_miles": 15600,
            "driver_age_years": 42,
            "credit": "good credit",
            "down_payment_pct": 15,
        }.items()
    )
    assert all(c.unit == "USD" for c in row.claims if c.field.endswith("_usd"))


def test_forecast_table_binds_each_age_to_its_own_amount() -> None:
    report = read(
        "depreciation",
        """# Toyota Camry Depreciation
## Expected Depreciation
| Age | Residual (%) | Resale Value |
|---|---|---|
| 3 years | 80% | $24,000 |
| 5 years | 65% | $19,500 |
""",
    )
    actual = [{c.field: c.value for c in row.claims} for row in report.rows]
    assert [(r["age_years"], r["resale_usd"]) for r in actual] == [(3, 24000), (5, 19500)]
    assert all("depreciation_pct" not in r for r in actual)


@pytest.mark.parametrize(
    ("path", "markdown"),
    [
        ("costs", "# Toyota Camry Costs\n## Calculator\n5-year total cost: $20,000"),
        ("costs", "# Toyota Camry Costs\n## Annual Expenses\nFuel: $1,000\nInterest: $300"),
        (
            "depreciation",
            "# Toyota Camry Depreciation\n## Similar Vehicles\n"
            "A Toyota Corolla will depreciate 40% after 5 years "
            "and have a resale value of $10,000.",
        ),
    ],
)
def test_other_scopes_do_not_supply_a_model_scenario(path: str, markdown: str) -> None:
    result = read(path, markdown)
    assert not result.rows
    assert result.coverage[0].status == "empty"


def test_cost_table_ignores_annual_column_and_preserves_five_year_cost() -> None:
    report = read(
        "costs",
        """# Toyota Camry Costs
## 5-Year Cost Breakdown
| Category | Annual | 5-year cost |
|:---|---:|---:|
| Insurance | $1,200 | $6,000 |
""",
    )
    (row,) = report.rows
    assert [c.value for c in row.claims if c.field == "insurance_usd"] == [6000]
    annual = read(
        "costs",
        "# Toyota Camry Costs\n## 5-Year Cost Breakdown\n"
        "| Category | Per year |\n|---|---|\n| Fuel | $200 |",
    )
    assert not annual.rows


def test_ownership_section_assumptions_retain_their_component_scope() -> None:
    result = read(
        "costs",
        """# Toyota Camry Cost of Ownership
The average cost of owning a Toyota Camry for 5 years is $30,250.
## Toyota Camry Depreciation
The depreciation chart assumes 13,500 miles per year.
## Toyota Camry Insurance
This estimate uses a 40-year-old driver with excellent credit.
## Toyota Camry Financing
The example assumes 18% down.
## Toyota Camry Fuel Costs
Based on driving 15,000 miles per year.
""",
    )
    (row,) = result.rows
    assert [(c.value, c.refs[0].locator) for c in row.claims if c.field == "annual_miles"] == [
        (15000, "Toyota Camry Fuel Costs · annual_miles")
    ]
    assert {c.field: c.value for c in row.claims}.items() >= {
        "driver_age_years": 40,
        "credit": "excellent credit",
        "down_payment_pct": 18,
    }.items()


def test_cost_chart_values_and_conflicting_publisher_prose_are_separate() -> None:
    result = read(
        "costs",
        """
# Toyota Camry Costs
The average cost of owning a Toyota Camry for 5 years is $7,000.
## 5-Year Cost Breakdown
$7,100
Total Cost for 5 Years
| Cost | Value | Percent |
| --- | --- | --- |
| [Insurance](/insurance) | $6,000 | 85% |
| [Fuel](/fuel) | $1,100 | 15% |
## Toyota Camry Fuel Costs
Assuming 13,500 miles driven per year.
""",
    )
    (row,) = result.rows
    assert {c.field: c.value for c in row.claims}.items() >= {
        "five_year_total_usd": 7100,
        "publisher_prose_total_usd": 7000,
        "insurance_usd": 6000,
        "fuel_usd": 1100,
        "annual_miles": 13500,
    }.items()


def test_cost_breakdown_reads_label_and_amount_on_separate_lines() -> None:
    result = read(
        "costs",
        """# Toyota Camry Cost to Own
## 5-Year Cost Breakdown
Depreciation
$7,870
Insurance: $8,100
Maintenance
An illustration below
$999
""",
    )
    (row,) = result.rows
    assert [(c.field, c.value) for c in row.claims if c.unit == "USD"] == [
        ("depreciation_usd", 7870),
        ("insurance_usd", 8100),
    ]


def test_heading_suffix_cannot_leak_into_forecast_or_assumption_evidence() -> None:
    report = read(
        "depreciation",
        """# Toyota Camry Depreciation — seller Morgan Example, sample@example.invalid
A Toyota Camry will depreciate 20% after 5 years and have a 5 year resale value of $18,000.
Assuming good condition and 10,000 miles per year.
""",
    )
    assert report.rows
    evidence = report.model_dump_json()
    assert "Morgan Example" not in evidence
    assert "sample@example.invalid" not in evidence


def test_ambiguous_mileage_omitted_and_inline_calculator_mileage_never_imported() -> None:
    heading = """# Toyota Camry Depreciation
A Toyota Camry will depreciate 25% after 5 years and have a 5 year resale value of $12,000.
"""
    ambiguous = read(
        "depreciation",
        heading + "Two scenarios use 12,500 miles per year and 15,500 miles per year.",
    )
    assert all(c.field != "annual_miles" for c in ambiguous.rows[0].claims)
    form = read(
        "depreciation",
        heading + "This chart assumes good condition. Calculator: drive 6,000 miles per year.",
    )
    assert all(c.field != "annual_miles" for c in form.rows[0].claims)


@pytest.mark.parametrize("amount", ["$4,500 per year", "$30,000 to $35,000", "$20,000 CAD"])
def test_cost_prose_needs_one_usd_amount_for_the_whole_period(amount: str) -> None:
    report = read(
        "costs",
        "# Toyota Camry Costs\nThe cost to own a Toyota Camry for 5 years is " + amount + ".",
    )
    assert not report.rows


@pytest.mark.parametrize("amount", ["$10,000\u2013$14,500", "$10,000 CAD", "$10,000/mo"])
def test_forecast_prose_requires_a_complete_usd_value(amount: str) -> None:
    report = read(
        "depreciation",
        "# Toyota Camry Depreciation\nA Toyota Camry will depreciate 20% after 5 years "
        f"and have a 5 year resale value of {amount}. The selling price when new is {amount}.",
    )
    fields = {c.field for c in report.rows[0].claims}
    assert "depreciation_pct" in fields
    assert fields.isdisjoint({"resale_usd", "baseline_usd"})


def test_conflicting_chart_and_prose_withhold_the_disputed_five_year_value_only() -> None:
    report = read(
        "depreciation",
        """# Toyota Camry Depreciation
A Toyota Camry will depreciate 20% after 5 years and have a 5 year resale value of $23,000.
## Expected Depreciation
| Age | Resale Value |
|---|---:|
| 3 years | $29,000 |
| 5 years | $27,000 |
""",
    )
    periods = [{c.field: c.value for c in row.claims} for row in report.rows]
    assert next(r for r in periods if r["age_years"] == 3)["resale_usd"] == 29000
    five = next(r for r in periods if r["age_years"] == 5)
    assert "resale_usd" not in five
    assert five["depreciation_pct"] == 20
    assert report.coverage[0].status == "partial"
    assert "5-year" in report.coverage[0].reason and "resale" in report.coverage[0].reason
