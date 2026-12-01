"""Score the independently specified C17 comparable set using injected Batches."""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal

from checks import grade_checks
from panel import Case, Probe, url_key
from transport import Attempt

from hearth.cars.analysis import analyze
from hearth.cars.contracts import Batch, CarQuery, Claim, Ref, Report, Row
from hearth.cars.render import render
from hearth.cars.vin import join_vin

SUBJECT_VIN = "VINREMOVED0000000"
_ATTRS: dict[str, str | int] = {
    "year": 2019,
    "make": "Toyota",
    "model": "Camry",
    "trim": "SE",
    "body": "Sedan",
    "fuel": "Gasoline",
    "drivetrain": "FWD",
    "generation": "XV70",
    "condition": "used",
    "title_label": "Clean title",
    "seller_type": "dealer",
    "fee_basis": "Dealer fees included",
    "tax_basis": "Before tax",
    "location": "Seattle, WA",
    "country": "US",
    "origin_zip": "98101",
    "distance_mi": 12,
    "miles": 35000,
}


def synthetic_vin(index: int) -> str:
    prefix = "4T1B11HK"
    remainder = f"KU{index:06d}"
    return next(vin for digit in "0123456789X" if join_vin(vin := f"{prefix}{digit}{remainder}"))


@dataclass(frozen=True, slots=True)
class MarketFixture:
    detail: str
    inventory: str
    now: datetime

    def row(
        self,
        card: str,
        vin: str,
        amount: int | None,
        *,
        subject: bool = False,
        age: timedelta = timedelta(),
        extra: dict[str, str | int] | None = None,
    ) -> Row:
        ref = Ref(
            source="autotrader" if subject else "truecar",
            url=self.detail if subject else self.inventory,
            read_at=self.now - age,
            locator=f"Synthetic comparable {card}",
        )
        fields = _ATTRS | {"vin": vin} | (extra or {})
        if amount is not None:
            fields["ask_usd"] = amount
        return Row(
            key=f"{ref.source}/{card}",
            kind="listing",
            refs=(ref,),
            claims=tuple(
                Claim(
                    field=key,
                    value=value,
                    refs=(ref,),
                    unit=(
                        "USD"
                        if key == "ask_usd"
                        else "mi"
                        if key in {"miles", "distance_mi"}
                        else None
                    ),
                )
                for key, value in fields.items()
            ),
        )

    def positive(self) -> tuple[Row, ...]:
        eligible = tuple(
            self.row(f"valid-{index}", synthetic_vin(index), amount)
            for index, amount in enumerate((19000, 20000, 21000, 22000, 23000), 1)
        )
        return (
            self.row("subject", SUBJECT_VIN, 22807, subject=True),
            *eligible,
            self.row("repeat-20k", synthetic_vin(2), 20000),
            self.row("repeat-subject", SUBJECT_VIN, 22807),
            self.row("outside-radius", synthetic_vin(6), 16000, extra={"distance_mi": 51}),
            self.row("hybrid", synthetic_vin(7), 17000, extra={"fuel": "Hybrid"}),
            self.row("rebuilt", synthetic_vin(8), 15000, extra={"title_label": "Rebuilt"}),
            self.row("outside-time", synthetic_vin(9), 18000, age=timedelta(hours=25)),
            self.row("unpriced", synthetic_vin(10), None),
        )


@dataclass(frozen=True, slots=True)
class Variation:
    id: str
    report: Report
    expected: tuple[tuple[str, int | str | Decimal], ...]
    passed: tuple[str, ...]
    failed: tuple[str, ...]
    included: tuple[str, ...]


def _variant(
    id: str,
    q: CarQuery,
    rows: tuple[Row, ...],
    expected: tuple[tuple[str, int | str | Decimal], ...],
) -> Variation:
    report = analyze(q, (Batch(rows=rows, coverage=()),))
    fields = {c.field: c.value for c in report.rows[0].claims} if report.rows else {}
    passed = tuple(field for field, value in expected if fields.get(field) == value)
    return Variation(
        id,
        report,
        expected,
        passed,
        tuple(field for field, _ in expected if field not in passed),
        tuple(row.key for row in report.rows),
    )


def variants(case: Case, probes: dict[str, Probe]) -> tuple[Variation, ...]:
    q = case.query()
    if case.id == "C16":
        return (_median_case(case, probes),)
    fixture = MarketFixture(
        url_key(case.sources["autotrader_detail"]),
        url_key(case.sources["truecar"]),
        probes["autotrader_detail"].at,
    )
    rows = fixture.positive()
    conflict = fixture.row("contradictory-20k", synthetic_vin(2), 20500)
    positive = (
        ("verdict", "above the typical range"),
        ("market_method", "Median fallback using cars within one model year"),
        ("market_typical_error_pct", Decimal("7.3")),
        ("unique_vehicles", 5),
        ("sample_median_usd", 21000),
        ("difference_usd", 1807),
        ("difference_pct", Decimal("8.6")),
        ("sample_min_usd", 19000),
        ("sample_max_usd", 23000),
    )
    abstain = (("verdict", "Insufficient evidence"), ("unique_vehicles", 4))
    original = fixture.row("subject", SUBJECT_VIN, 22807, subject=True, extra={"miles": 35112})
    original = original.model_copy(
        update={
            "claims": (
                *tuple(
                    c.model_copy(update={"qualifier": "listing field"}) if c.field == "miles" else c
                    for c in original.claims
                ),
                Claim(
                    field="miles",
                    value=27012,
                    refs=original.refs,
                    unit="mi",
                    qualifier="dealer description",
                ),
            )
        }
    )
    return (
        _variant(
            "C17/original-injected",
            q,
            (original, *rows[1:]),
            (("verdict", "Insufficient evidence"),),
        ),
        _variant("C17/positive", q, rows, positive),
        _variant(
            "C17/four-comps", q, tuple(r for r in rows if r.key != "truecar/valid-5"), abstain
        ),
        _variant("C17/conflicting-ask", q, (*rows, conflict), abstain),
    )


def _median_case(case: Case, probes: dict[str, Probe]) -> Variation:
    fixture = MarketFixture(
        url_key(case.sources["autotrader_detail"]),
        url_key(case.sources["truecar"]),
        probes["truecar"].at,
    )
    # Only the subject's full VIN was supplied in the panel. Construct the other fixture
    # VINs with the reported serial suffixes and verify their check digits.
    trim: dict[str, str | int] = {"trim": "SE Automatic"}
    rows = (
        fixture.row(
            "lynnwood",
            SUBJECT_VIN,
            22807,
            extra=trim
            | {
                "location": "Lynnwood, WA",
                "miles": 35112,
            },
        ),
        fixture.row(
            "everett",
            synthetic_vin(258307),
            18199,
            extra=trim
            | {
                "location": "Everett, WA",
                "miles": 71200,
            },
        ),
        fixture.row(
            "florida",
            synthetic_vin(768214),
            15200,
            extra=trim
            | {
                "location": "Tampa, FL",
                "miles": 96800,
            },
        ),
        fixture.row(
            "detail-repeat",
            SUBJECT_VIN,
            22807,
            subject=True,
            extra=trim
            | {
                "location": "Lynnwood, WA",
                "miles": 27012,
            },
        ),
        fixture.row("different-trim", synthetic_vin(2), 11000, extra={"trim": "LE Automatic"}),
        fixture.row("mileage-outside", synthetic_vin(3), 12000, extra=trim | {"miles": 100001}),
    )
    case_result = _variant(
        "C16/injected",
        case.query(),
        rows,
        (
            ("unique_vehicles", 3),
            ("sample_median_usd", 18199),
        ),
    )
    amounts = tuple(
        c.value
        for r in case_result.report.rows
        for c in r.claims
        if c.field == "comparable_price_usd"
    )
    trace_ok = amounts == (15200, 18199, 22807) and case_result.report.excluded == (
        ("active filters", 2),
        ("duplicate", 1),
    )
    field = "selection and sorted asks"
    return (
        replace(case_result, passed=(*case_result.passed, field))
        if trace_ok
        else replace(case_result, failed=(*case_result.failed, field))
    )


def verify_variant(case: Case, variation: Variation, attempts: tuple[Attempt, ...]) -> bool:
    """Apply the independent sample formula check in addition to fixture gold."""
    report = variation.report
    checks = grade_checks(
        case, report, render(report, case.query()), attempts, synthetic=False, live=True
    )
    return not variation.failed and checks["sample"] == "pass"
