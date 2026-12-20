"""Independent public-guide examples. Values deliberately differ from the dated panel."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from hearth.models import Document
from hearth.offers.cars.contracts import Batch, CarQuery, ReadTarget, Row
from hearth.offers.cars.registry import providers

BY_KEY = {p.key: p for p in providers()}
KBB = "https://www.kbb.com/toyota/camry/2020/"
AT = datetime(2026, 4, 12, 11, 30, tzinfo=UTC)
Q = CarQuery(kind="value", make="Toyota", model="Camry", years=(2020, 2020), topic="guide")
PAGE = """# Used 2020 Toyota Camry
## Annual Depreciation
National average. Values in Good condition.
| Year | Trade-In Value | Resale Value | Depreciation |
| --- | --- | --- | --- |
| 2024 | $12,400 | $14,900 | $1,260 |
| Now | $11,850 | $14,155.50 | $744.50 |

## Fair Purchase Price
ZIP code: 02110
| Style | Fair Purchase Price | Original MSRP |
| --- | --- | --- |
| LE Sedan 4D | $15,400 | $24,500 |
| XSE Sedan 4D | $18,990 | $29,800 |
"""


def _fields(row: Row) -> dict[str, object]:
    return {c.field: c.value for c in row.claims}


def _parse(key: str, url: str, text: str, query: CarQuery = Q, **changes: object) -> Batch:
    provider = BY_KEY[key]
    target = ReadTarget(source=key, url=url, role="guide")
    doc = Document.model_validate(
        {
            "url": url,
            "final_url": url,
            "status": "ok",
            "markdown": text,
            "fetched_at": AT,
            **changes,
        }
    )
    return provider.parse(query, target, doc)


def test_annual_and_trim_tables_keep_period_scope_and_price_basis() -> None:
    result = _parse("kbb", KBB, PAGE)
    now = next(row for row in result.rows if _fields(row).get("valuation_period") == "Now")
    assert _fields(now) == {
        "year": 2020,
        "make": "Toyota",
        "model": "Camry",
        "valuation_period": "Now",
        "region": "National average",
        "condition": "Good",
        "trade_in_usd": 11850,
        "resale_usd": Decimal("14155.50"),
        "depreciation_usd": Decimal("744.50"),
    }
    xse = next(row for row in result.rows if _fields(row).get("trim") == "XSE Sedan 4D")
    assert _fields(xse)["fair_purchase_usd"] == 18990
    assert _fields(xse)["zip"] == "02110"
    assert "condition" not in _fields(xse)
    assert len({r.key for r in result.rows}) == len(result.rows) == 4
    assert all(
        ref.read_at == AT and ref.url == KBB and ref.locator
        for row in result.rows
        for c in row.claims
        for ref in c.refs
    )
    assert not {c.field for row in result.rows for c in row.claims} & {"vin", "ask_usd"}


def test_guide_never_turns_an_aggregate_range_into_a_point_or_a_vin_appraisal() -> None:
    page = """# 2020 Toyota Camry
## Annual Depreciation
| Year | Trade-in value | Resale value |
| --- | --- | --- |
| Now | $8,000 \u2013 $11,000 | $12,800 |
"""
    result = _parse("kbb", KBB, page)
    assert [_fields(row)["resale_usd"] for row in result.rows] == [12800]
    assert "trade_in_usd" not in _fields(result.rows[0])
    vin = Q.model_copy(update={"vin": "000TEST023X000341"})
    assert not _parse("kbb", KBB, PAGE, vin).rows


@pytest.mark.parametrize(
    "change",
    [
        {"status": "blocked", "http_status": 403},
        {"title": "Verification failed"},
        {"markdown": PAGE + "\n## Access denied\nPlease complete verification."},
        {"markdown": "Please verify you are human to continue"},
    ],
)
def test_wall_precedes_values_even_on_ok_document(change: dict[str, object]) -> None:
    result = _parse("kbb", KBB, PAGE, **change)
    assert not result.rows and result.coverage[0].status == "refused"
    assert result.coverage[0].human_action == "Open this public page in your browser."


def test_a_429_on_an_ok_document_says_wait_not_open_in_your_browser() -> None:
    result = _parse("kbb", KBB, PAGE, http_status=429)
    assert not result.rows and result.coverage[0].status == "refused"
    assert "rate limit" in result.coverage[0].reason.lower()
    assert result.coverage[0].human_action == "Wait, then read this public page again."


def test_identity_drift_or_unrelated_table_cannot_supply_model_prices() -> None:
    assert not _parse("kbb", KBB, PAGE.replace("2020 Toyota Camry", "2021 Toyota Camry")).rows
    assert not _parse("kbb", KBB, PAGE, final_url=KBB.replace("camry", "corolla")).rows
    assert not _parse("kbb", KBB, PAGE, Q.model_copy(update={"model": "Camry Hybrid"})).rows
    assert not _parse(
        "kbb",
        KBB,
        PAGE.replace("## Annual Depreciation", "## Related models").split("## Fair Purchase Price")[
            0
        ],
    ).rows


def test_targets_respect_supplied_sources_and_never_auto_request_failed_forms() -> None:
    assert [t.url for t in BY_KEY["kbb"].targets(Q)] == [KBB]
    assert not BY_KEY["edmunds"].targets(Q)
    assert not BY_KEY["kbb"].targets(
        Q.model_copy(update={"urls": ("https://www.tesla.com/current-offers",)})
    )
    for suffix in ("?loanId=123", "#appraise", "checkout/", "../2020/", "%2f"):
        assert not BY_KEY["kbb"].matches(KBB + suffix)
    assert not BY_KEY["kbb"].matches(KBB.replace("www.", "user@www."))
    assert not BY_KEY["kbb"].matches(KBB.replace("www.", "api."))


@pytest.mark.parametrize(
    "heading",
    ["2020 Toyota Camry Hybrid", "2020 Toyota Corolla", "2021 Toyota Camry", "2020 Honda Accord"],
)
def test_correct_title_cannot_overrule_conflicting_main_heading(heading: str) -> None:
    page = PAGE.replace("Used 2020 Toyota Camry", heading)
    assert not _parse("kbb", KBB, page, title="2020 Toyota Camry Values").rows


@pytest.mark.parametrize(
    "heading",
    [
        "## Similar vehicles\n### Annual Depreciation",
        "## 2020 Toyota Corolla Annual Depreciation",
        "## 2021 Toyota Camry Annual Depreciation",
    ],
)
def test_other_models_and_nested_sections_are_excluded(heading: str) -> None:
    page = PAGE.replace("## Annual Depreciation", heading).split("## Fair Purchase Price")[0]
    assert not _parse("kbb", KBB, page).rows


def test_unsuitable_source_returns_no_price_for_a_different_topic() -> None:
    result = _parse("kbb", KBB, PAGE, Q.model_copy(update={"topic": "incentives", "urls": (KBB,)}))
    assert not result.rows and result.coverage[0].status == "unsupported"


def test_conditions_and_zip_columns_remain_bound_to_each_guide_row() -> None:
    page = """# 2020 Toyota Camry
## Annual Depreciation
| Year | Condition | ZIP Code | Private Party Value |
| --- | --- | --- | --- |
| Now | Fair | 02110 | $12,100 |
| Now | Good | 60601 | $13,400 |
"""
    rows = _parse("kbb", KBB, page).rows
    assert [
        (_fields(r)["condition"], _fields(r)["zip"], _fields(r)["private_party_usd"]) for r in rows
    ] == [("Fair", "02110", 12100), ("Good", "60601", 13400)]
    assert rows[0].key != rows[1].key
    assert len(_parse("kbb", KBB, page, Q.model_copy(update={"zip": "02110"})).rows) == 1


def test_past_change_and_current_prose_are_independently_labelled() -> None:
    page = (
        "# 2020 Toyota Camry\n## Depreciation\n"
        "A 2020 Toyota Camry has depreciated $4,500 or 20% in the last 3 years "
        "and has a current resale value of $18,000 and trade-in value of $15,600."
    )
    (row,) = _parse("kbb", KBB, page).rows
    assert (
        _fields(row).items()
        >= {
            "resale_usd": 18000,
            "trade_in_usd": 15600,
            "past_depreciation_usd": 4500,
            "past_depreciation_pct": 20,
            "depreciation_period_years": 3,
        }.items()
    )


def test_private_or_unknown_text_in_style_cell_cannot_become_a_trim() -> None:
    page = PAGE.replace("LE Sedan 4D", "EXAMPLE NAME").replace("XSE Sedan 4D", "ABC1234")
    result = _parse("kbb", KBB, page)
    assert all("trim" not in _fields(row) for row in result.rows)


def test_comparison_heading_and_ambiguous_scopes_cannot_identify_a_quote() -> None:
    for title in (
        "Compare 2020 Toyota Corolla vs. 2020 Toyota Camry",
        "2020 Toyota Camry - Hybrid",
    ):
        assert not _parse("kbb", KBB, PAGE, title=title).rows
    page = PAGE.split("## Fair Purchase Price", maxsplit=1)[0].replace(
        "National average.", "ZIP 02110 and ZIP 60601."
    )
    assert not _parse("kbb", KBB, page).rows


def test_identical_trim_prices_are_counted_once_and_conflicting_prices_withheld() -> None:
    src = "| XSE Sedan 4D | $18,990 | $29,800 |"
    repeat = _parse("kbb", KBB, PAGE + src)
    assert len(repeat.rows) == len({r.key for r in repeat.rows})
    diff = _parse("kbb", KBB, PAGE + src.replace("$18,990", "$16,990"))
    assert diff.coverage[0].status == "partial"
    assert not any(_fields(r).get("trim") == "XSE Sedan 4D" for r in diff.rows)


def test_vehicle_columns_override_a_general_table_heading() -> None:
    page = """# 2020 Toyota Camry
## Fair Purchase Prices
| Make | Model | Trim | Fair Purchase Price |
| --- | --- | --- | --- |
| Honda | Accord | LX | $29,900 |
## Annual Depreciation
| Year | Trim | Resale Value |
| --- | --- | --- |
| Now | XSE | $18,000 |
"""
    rows = _parse("kbb", KBB, page, Q.model_copy(update={"trim": "XSE"})).rows
    assert len(rows) == 1 and _fields(rows[0])["trim"] == "XSE"
    assert _fields(rows[0])["resale_usd"] == 18000
    assert len(_parse("kbb", KBB, page).rows) == 1


def test_zip_in_heading_filters_even_without_zip_in_table() -> None:
    page = PAGE.replace(
        "## Fair Purchase Price\nZIP code: 02110", "## Fair Purchase Price for ZIP 02110"
    )
    assert not any(
        _fields(row).get("trim")
        for row in _parse("kbb", KBB, page, Q.model_copy(update={"zip": "60601"})).rows
    )


def test_current_prose_and_historical_rows_can_coexist() -> None:
    page = PAGE.replace(
        "| Now | $11,850 | $14,155.50 | $744.50 |",
        "A 2020 Toyota Camry has a current resale value of $18,000.",
    )
    assert any(_fields(r).get("resale_usd") == 18000 for r in _parse("kbb", KBB, page).rows)
