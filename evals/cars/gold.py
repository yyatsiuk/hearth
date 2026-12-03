"""Bind typed gold assertions to a dated publisher and the intended subject."""

import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal
from urllib.parse import urlsplit

from panel import Case, Gold, GoldValue, Probe, route_key, source_key, url_key
from transport import Attempt, refused

from hearth.offers.cars.contracts import Claim, Ref, Report, Row

Verdict = Literal["pass", "fail", "missing", "pending", "drift"]
_ODOMETER = {"odometer_card_mi": "listing field", "odometer_prose_mi": "dealer description"}
_TRIMS = {"lx_msrp_usd": "LX", "sport_touring_hybrid_msrp_usd": "Sport Touring Hybrid"}
_PACKAGES = {"one_report_usd": 1, "two_reports_usd": 2, "five_reports_usd": 5}
_NUMERIC_UNITS = {
    "miles": "mi",
    "indicated_miles": "mi",
    "distance_mi": "mi",
    "odometer_card_mi": "mi",
    "odometer_prose_mi": "mi",
    "age_years": None,
    "city_mpg": "MPG_US",
    "highway_mpg": "MPG_US",
    "combined_mpg": "MPG_US",
    "overall_stars": "stars",
    "rollover_stars": "stars",
    "engine_l": "L",
    "days": "days",
    "days_listed": "days",
    "term_months": "months",
    "max_term_months": "months",
    "unique_vehicles": "count",
    "unique_reports": "count",
}
_ALIASES = {
    "damage": ("damage", "primary_damage"),
    "days": ("days", "access_days"),
    "max_term_months": ("max_term_months", "term_months"),
    "engine_l": ("engine_l", "engine_displacement_l"),
    "zip": ("zip", "origin_zip"),
    "sorted_asks_usd": ("comparable_price_usd",),
    "action_ids": ("action_id",),
}
# Use identifiers independently of the asserted value. Several cases have adjacent
# vehicles/components on the same URL, so URL/date attribution alone is insufficient.
_BINDINGS: dict[str, dict[str, str]] = {
    "C01/autotempest": {"location": "Auburn, WA", "model": "Camry", "trim": "SE"},
    "C02/carvana": {"year": "2017", "model": "Camry", "trim": "XLE"},
    "C06/hemmings": {"year": "1965", "model": "Mustang"},
    "C08/bat_live": {"year": "2014", "make": "Ferrari", "model": "F12berlinetta"},
    "C09/cab": {"year": "1989", "make": "BMW", "model": "318i"},
    "C09/cab_sold": {"year": "1989", "make": "BMW", "model": "318i"},
    "C10/cab": {"year": "2021", "make": "Mercedes-AMG", "model": "G63"},
    "C15/autotrader_detail": {"year": "2019", "model": "Camry"},
    "C15/truecar": {"year": "2019", "model": "Camry"},
    "C18/autotrader_detail": {"year": "2019", "model": "Camry"},
    "C19/kbb": {"valuation_period": "Now"},
    "C20/caredge": {"age_years": "5"},
    "C18/lithia_detail": {"year": "2022", "model": "Camry"},
    "C22/tesla_offers": {"model": "Model 3", "trim": "Performance"},
    "C23/subaru_offers": {"year": "2026", "model": "Solterra", "trim": "Premium"},
    "C28/recalls": {"component": "SEAT BELTS:FRONT:BUCKLE ASSEMBLY"},
    "C29/recalls": {"component": "FUEL SYSTEM, GASOLINE:DELIVERY:FUEL PUMP"},
    "C31/complaints": {"component": "STEERING"},
    "C35/epa": {"epa_id": "31873"},
    "C37/cab_sold": {"year": "1989", "make": "BMW", "model": "318i"},
}
_COHORT_FIELDS = {"unique_vehicles", "sample_median_usd", "sorted_asks_usd"}


@dataclass(frozen=True, slots=True)
class Assertion:
    probe: str
    locator: str
    field: str
    status: Verdict
    observed: str = ""


def _norm(value: str) -> str:
    return " ".join(value.casefold().split())


@dataclass(frozen=True, slots=True)
class Binding:
    source: str
    url: str
    doc_url: str
    at: datetime

    def allows(self, ref: Ref) -> bool:
        return (
            ref.source == self.source
            and ref.url in {self.url, self.doc_url}
            and ref.read_at == self.at
            and bool(ref.locator.strip())
        )

    def claim(self, claim: Claim) -> bool:
        return any(self.allows(ref) for ref in claim.refs)


def bindings(case: Case, gold: Gold, probe: Probe, attempts: tuple[Attempt, ...]) -> Binding | None:
    if gold.probe not in case.sources:
        return None
    address = route_key(case.sources[gold.probe])
    source = source_key(gold.probe)
    urls = {address, route_key(probe.requested), route_key(probe.landed)}
    for attempt in attempts:
        if (
            route_key(attempt.target.url) in urls
            and attempt.target.source == source
            and attempt.doc
            and attempt.doc.ok
            and not refused(attempt.doc)
        ):
            return Binding(
                source, attempt.target.url, url_key(attempt.doc.final_url), attempt.doc.fetched_at
            )
    return None


def _bound_rows(case: Case, gold: Gold, binding: Binding, report: Report) -> tuple[Row, ...]:
    expected = dict(_BINDINGS.get(f"{case.id}/{gold.probe}", {}))
    if case.id == "C32" and gold.locator.startswith("PE22003:"):
        expected["action_id"] = "PE22003"
    # The panel supplies the subject in its selectors, labelled card, or detail URL.
    # A captured or live listing can have a different identity from the bundled replay.
    if vin := case.query().vin:
        expected["vin"] = vin
    elif isinstance(vin_field := gold.expect.get("vin"), str) and len(vin_field) == 17:
        expected["vin"] = vin_field
    if stock := gold.expect.get("stock_id"):
        expected["stock_id"] = str(stock)
    if lot := re.search(r"/lot/(?:[12]-)?(\d+)(?:/|$)", urlsplit(binding.url).path):
        expected["lot_id"] = lot[1]
    elif gold.probe == "history_lot" and (label := re.search(r"\b(\d{6,12})\b", gold.locator)):
        expected["lot_id"] = label[1]
    selected: list[Row] = []
    for row in report.rows:
        if not (
            any(binding.allows(ref) for ref in row.refs) or any(map(binding.claim, row.claims))
        ):
            continue
        if all(
            any(
                c.field == field and _norm(str(c.value)) == _norm(value) and binding.claim(c)
                for c in row.claims
            )
            for field, value in expected.items()
        ):
            selected.append(row)
    return tuple(selected)


def _observed(row: Row, field: str, binding: Binding) -> tuple[Claim, ...]:
    return tuple(c for c in row.claims if c.field == field and binding.claim(c))


def _same(row: Row, field: str, value: str | int, binding: Binding) -> bool:
    return any(_norm(str(c.value)) == _norm(str(value)) for c in _observed(row, field, binding))


def _project(
    row: Row,
    field: str,
    binding: Binding,
) -> tuple[Claim, ...]:
    if field in _ODOMETER:
        return tuple(
            c
            for c in _observed(row, "miles", binding)
            if _ODOMETER[field] in _norm(c.qualifier or "")
        )
    if field in _TRIMS:
        if not _same(row, "trim", _TRIMS[field], binding):
            return ()
        return _observed(row, "msrp_usd", binding)
    if field in _PACKAGES:
        package = _PACKAGES[field]
        if any(
            _same(row, key, package, binding)
            for key in ("report_count", "package_count", "reports")
        ):
            return tuple(
                c
                for key in ("report_price_usd", "package_price_usd", "price_usd")
                for c in _observed(row, key, binding)
            )
    if field in _SUMMARY_PROJECTIONS:
        return _project_summary(row, field, binding)
    return tuple(c for key in _ALIASES.get(field, (field,)) for c in _observed(row, key, binding))


_SUMMARY_PROJECTIONS = {
    "epa_24_id",
    "epa_15_turbo_id",
    "steering_only",
    "most_frequent_count",
    "most_frequent_exact_label",
}


def _project_summary(row: Row, field: str, binding: Binding) -> tuple[Claim, ...]:
    if field in {"epa_24_id", "epa_15_turbo_id"}:
        expected = "2.4" if field == "epa_24_id" else "1.5"
        return tuple(
            c
            for c in _observed(row, "epa_id", binding)
            if expected in (c.qualifier or "") or _same(row, "engine_l", expected, binding)
        )
    if field in {"most_frequent_count", "steering_only"}:
        group = "STEERING" if field == "steering_only" else "FORWARD COLLISION AVOIDANCE"
        if _same(row, "component", group, binding):
            return _observed(row, "component_count", binding)
    if field == "most_frequent_exact_label" and _observed(row, "unique_reports", binding):
        return _observed(row, "component", binding)
    return ()


def _unit(field: str) -> str | None:
    if field.endswith("_usd"):
        return "USD"
    if field.endswith("_pct"):
        return "percent"
    return _NUMERIC_UNITS.get(field)


def _typed(value: object) -> tuple[str, object]:
    if type(value) is bool:
        return ("bool", value)
    if type(value) in (int, float, Decimal):
        return ("number", Decimal(str(value)))
    if isinstance(value, str):
        return ("text", _norm(value))
    return ("absent", None)


def _same_values(field: str, observed: tuple[Claim, ...], expected: GoldValue) -> bool:
    if expected is None:
        return not observed
    unit = _unit(field)
    if unit and any(c.unit != unit for c in observed):
        return False
    values = tuple(dict.fromkeys(_typed(c.value) for c in observed))
    if isinstance(expected, list):
        if field == "sorted_asks_usd":
            actual = tuple(Decimal(c.value) for c in observed if type(c.value) in (Decimal, int))
            required = tuple(Decimal(str(value)) for value in expected)
            return actual == required
        return set(values) == {_typed(value) for value in expected}
    return values == (_typed(expected),)


def _category(
    case: Case, report: Report, rows: tuple[Row, ...], field: str, binding: Binding
) -> tuple[bool, ...]:
    if field == "exclude_beyond_radius":
        distance = [
            Decimal(c.value)
            for row in rows
            for c in row.claims
            if c.field == "distance_mi" and type(c.value) in (int, Decimal)
        ]
        mentioned = any(
            c.source == binding.source
            and c.url in {binding.url, binding.doc_url}
            and c.read_at == binding.at
            and "beyond radius" in c.reason.casefold()
            for c in report.coverage
        )
        return (mentioned and all(v <= (case.query().radius_mi or 0) for v in distance),)
    return ()


def _c16(report: Report, locator: str) -> bool:
    vins = {
        row.key.removeprefix("vin/")[-6:]
        for row in report.rows
        if row.key.startswith("vin/") and any(c.field == "comparable_price_usd" for c in row.claims)
    }
    # The dated panel names the three comparable serials independently of the rows.
    cohort = locator.partition("VIN suffixes ")[2].split(";", 1)[0]
    required = set(re.findall(r"\b[A-HJ-NPR-Z0-9]{6}\b", cohort.upper(), re.ASCII))
    return len(required) == 3 and vins == required


def grade_gold(
    case: Case,
    report: Report,
    probes: dict[str, Probe],
    attempts: tuple[Attempt, ...],
    *,
    live: bool,
) -> tuple[Assertion, ...]:
    return tuple(
        assertion
        for gold in case.gold
        for assertion in _grade_group(case, gold, report, probes[gold.probe], attempts, live=live)
    )


def _grade_group(
    case: Case,
    gold: Gold,
    report: Report,
    probe: Probe,
    attempts: tuple[Attempt, ...],
    *,
    live: bool,
) -> tuple[Assertion, ...]:
    binding = bindings(case, gold, probe, attempts)
    if binding is None:
        return tuple(Assertion(gold.probe, gold.locator, name, "pending") for name in gold.expect)
    rows = _bound_rows(case, gold, binding, report)
    return tuple(
        _grade_field(case, gold, report, binding, rows, name, live=live) for name in gold.expect
    )


def _grade_field(
    case: Case,
    gold: Gold,
    report: Report,
    binding: Binding,
    rows: tuple[Row, ...],
    name: str,
    *,
    live: bool,
) -> Assertion:
    expected = gold.expect[name]
    special = _category(case, report, rows, name, binding)
    observed = tuple(c for row in rows for c in _project(row, name, binding))
    exact = special == (expected,) if special else _same_values(name, observed, expected)
    found = bool(special or rows)
    if case.id == "C16" and name in _COHORT_FIELDS and not live:
        exact &= _c16(report, gold.locator)
    status: Verdict
    if found and exact:
        status = "pass"
    elif not found or (not observed and not special):
        status = "missing"
    elif live and case.mode != "stable" and _same_values_type(name, observed, expected):
        status = "drift"
    else:
        status = "fail"
    # Keep mismatched values out of diagnostic output. They may contain raw contact text.
    shown = ", ".join(str(c.value) for c in observed if type(c.value) in (int, Decimal))
    return Assertion(gold.probe, gold.locator, name, status, shown)


def _same_values_type(name: str, observed: tuple[Claim, ...], expected: GoldValue) -> bool:
    if expected is None or not observed:
        return False
    example = next(iter(expected), None) if isinstance(expected, list) else expected
    unit = _unit(name)
    return all(
        _typed(c.value)[0] == _typed(example)[0] and (not unit or c.unit == unit) for c in observed
    )
