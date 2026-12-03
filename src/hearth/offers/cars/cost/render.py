"""Compact Markdown for an ownership estimate or a side-by-side comparison."""

import re
from decimal import Decimal
from zoneinfo import ZoneInfo

from hearth.offers.cars.contracts import Ref
from hearth.offers.cars.cost.curve import MILEAGE_FLOOR, MILEAGE_SHARE, MIN_COHORT, SWEET_SPOT_PCT
from hearth.offers.cars.cost.models import Assumptions, CostKind, CostLine, CostReport, VehicleCost

_PACIFIC = ZoneInfo("America/Los_Angeles")
_SOURCES = {
    "epa": "EPA/DOE",
    "eia": "EIA",
    "vpic": "NHTSA vPIC",
    "caredge": "CarEdge",
    "caredge_maintenance": "CarEdge",
    "repairpal": "RepairPal",
    "autotempest": "AutoTempest",
    "autotrader": "Autotrader",
    "truecar": "TrueCar",
    "carmax": "CarMax",
    "carvana": "Carvana",
    "lithia": "Lithia",
    "cargurus": "CarGurus",
    "autolist": "Autolist",
    "carscom": "Cars.com",
    "cars_com": "Cars.com",
}
_ORDER: tuple[CostKind, ...] = (
    "Fuel",
    "Electricity",
    "Energy",
    "Depreciation",
    "Insurance",
    "Maintenance and repairs",
)


def _text(value: str) -> str:
    for char in ("\\", "|", "*", "`", "<", ">", "[", "]"):
        value = value.replace(char, "\\" + char)
    return value


def _money(value: Decimal) -> str:
    if not value:
        return "$0"
    return f"{'-' if value < 0 else ''}${abs(value):,.0f}"


def _range(low: Decimal, high: Decimal | None, divisor: int = 1) -> str:
    first = _money(low / divisor)
    last = _money(high / divisor) if high is not None else first
    return first if first == last else f"{first} to {last}"


def _source(ref: Ref) -> str:
    name = _SOURCES.get(ref.source, ref.source)
    when = (
        ref.published_on.strftime("%b %Y")
        if ref.source == "eia" and ref.published_on and "Electricity" in ref.locator
        else str(ref.published_on or ref.read_at.astimezone(_PACIFIC).date())
    )
    return f"[{name}]({ref.url}) {when}"


def _references(items: tuple[Ref, ...]) -> str:
    return " · ".join(dict.fromkeys(_source(item) for item in items))


def _name(case: VehicleCost) -> str:
    vehicle = case.vehicle
    return _text(f"{vehicle.year} {vehicle.make} {vehicle.model}") if vehicle else "Unresolved car"


def _line_source(line: CostLine) -> str:
    evidence = "Listings below" if line.name == "Depreciation" else _references(line.source)
    return f"{evidence}. {_text(line.basis)}"


_MARKET_READS = frozenset(
    {"autotempest", "autotrader", "truecar", "carmax", "carvana", "lithia", "cargurus", "autolist"}
)


def _coverage(case: VehicleCost) -> str:
    issues = []
    for item in case.coverage:
        if item.status == "ok":
            continue
        name = _SOURCES.get(item.source, item.source)
        when = f" {item.read_at.astimezone(_PACIFIC).date()}" if item.read_at else ""
        reason = _text(item.reason.rstrip("."))
        if item.source in _MARKET_READS:
            if item.status not in {"refused", "paywall"}:
                continue  # The complete inventory receipts are available in the JSON report.
            code = re.search(r"HTTP \d{3}", reason)
            status = f"refused ({code[0]})" if code else "refused"
            issues.append(f"{name}{when} {status}")
        elif item.status == "not_found":
            code = re.search(r"HTTP \d{3}", reason)
            status = code[0] if code else "not found"
            issues.append(f"{name}{when} {status}")
        else:
            issues.append(f"[{name}]({item.url}){when} {reason}")
    return " · ".join(dict.fromkeys(issues))


def _medians(case: VehicleCost) -> str:
    """Say what the age medians are: a buyer read them against the fitted figure (2026-11-26)."""
    label = f"Asking-price medians by age (min n={MIN_COHORT})"
    cohort = any(
        line.name == "Depreciation" and line.basis.startswith("Cohort medians")
        for line in case.lines
    )
    if cohort:
        return f"{label}, the basis of the depreciation row"
    fitted = any(line.name == "Depreciation" for line in case.lines)
    return f"{label}, for reference, not the basis of the depreciation row" if fitted else label


def _curve(case: VehicleCost, assumptions: Assumptions) -> str:
    curve = case.curve
    if curve is None:
        return (
            f"Listings · 0 cars from 0 platforms · {case.listings_scope}."
            if case.listings_scope
            else ""
        )
    start = curve.as_of_year - case.vehicle.year if case.vehicle else 0
    end = start + assumptions.years
    points = {p.age: p for p in curve.points}
    ages = [start, end]
    snippets = []
    for age in ages:
        point = points.get(age)
        ask = _money(point.median_ask) if point and point.median_ask is not None else "withheld"
        drop = (
            f", next-year drop {_money(point.drop_usd)} ({point.drop_pct:.1f}%)"
            if age == start and point and point.drop_usd is not None and point.drop_pct is not None
            else ""
        )
        snippets.append(f"age {age} {ask} (n={point.count if point else 0}){drop}")
    sweet = (
        f" Sweet spot age {curve.sweet_spot_age} (observed later losses below {SWEET_SPOT_PCT}%)."
        if curve.sweet_spot_age is not None
        else ""
    )
    dates = ", ".join(
        sorted({str(r.read_at.astimezone(_PACIFIC).date()) for r in case.listings_sources})
    )
    platforms = ", ".join(_SOURCES.get(key, key) for key in case.listings_platforms)
    mileage_pct = MILEAGE_SHARE * 100
    count = sum(point.count for point in curve.points)
    return (
        f"Listings · {count} cars/{len(case.listings_platforms)} platforms ({platforms}), {dates}. "
        f"{case.listings_scope}. Within ±{mileage_pct:.0f}% of year-median miles "
        f"(min ±{MILEAGE_FLOOR:,}). One median ask per VIN. "
        f"{_medians(case)} · {' · '.join(snippets)}.{sweet} "
        "Full curve in JSON."
    )


def _details(case: VehicleCost, assumptions: Assumptions, *, curve: bool) -> list[str]:
    omissions = f"Not included — {', '.join(case.omitted)}."
    result = [omissions]
    result.extend(_text(note) for note in case.notes)
    if issues := _coverage(case):
        result.append(issues + ".")
    if curve and (sample := _curve(case, assumptions)):
        result.append(sample)
    return result


def _single(case: VehicleCost, assumptions: Assumptions) -> list[str]:
    year = assumptions.years
    title = f"**{_name(case)}**"
    if case.configuration:
        title += f" · {_text(case.configuration)}"
        if case.configuration_source and not any(
            line.name in {"Fuel", "Electricity"} for line in case.lines
        ):
            title += f" · {_source(case.configuration_source)}"
    table = [title, "", "| Cost | Period | Per year | Source |", "|---|---:|---:|---|"]
    table.extend(
        f"| {line.name} | {_range(line.period_usd, line.upper_period_usd)} | "
        f"{_range(line.period_usd, line.upper_period_usd, year)} "
        f"| {_line_source(line)} |"
        for line in case.lines
    )
    if (total := case.total_usd) is not None:
        label = "Partial total" if case.omitted else "Total"
        table.append(
            f"| **{label}** | **{_range(total, case.upper_total_usd)}** | "
            f"**{_range(total, case.upper_total_usd, year)}** | Rows above |"
        )
    else:
        table.append("| Partial total | — | — | No priced lines |")
    return [*table, "", *_details(case, assumptions, curve=True)]


def _compare(cases: tuple[VehicleCost, ...], assumptions: Assumptions) -> list[str]:
    year = assumptions.years
    cols = tuple(
        f"{_name(case)} · {_text(case.configuration)}" if case.configuration else _name(case)
        for case in cases
    )
    table = [
        "| Cost (period / per year) | " + " | ".join(cols) + " |",
        "|---|" + "---|" * len(cols),
    ]
    indexed = [{line.name: line for line in case.lines} for case in cases]
    for kind in _ORDER:
        if not any(kind in lines for lines in indexed):
            continue
        cells = [
            f"{_range(line.period_usd, line.upper_period_usd)} / "
            f"{_range(line.period_usd, line.upper_period_usd, year)}. {_line_source(line)}"
            if (line := lines.get(kind))
            else "—"
            for lines in indexed
        ]
        table.append(f"| {kind} | " + " | ".join(cells) + " |")
    totals = [
        f"{_range(total, case.upper_total_usd)} / {_range(total, case.upper_total_usd, year)}"
        if (total := case.total_usd) is not None
        else "—"
        for case in cases
    ]
    label = "Partial totals" if any(case.omitted for case in cases) else "Totals"
    table.append(f"| **{label}** | " + " | ".join(totals) + " |")
    table.append("")
    for title, case in zip(cols, cases, strict=True):
        table.append(f"- **{title}**. " + " ".join(_details(case, assumptions, curve=True)))
    return table


def render_cost(report: CostReport) -> str:
    assumptions = report.assumptions
    rows = [
        f"Assumptions · {assumptions.years} years, {assumptions.miles_per_year:,} mi/year, "
        "constant U.S. energy prices, EV charging at home. USD, rounded.",
        "",
    ]
    if len(report.cases) == 1:
        rows.extend(_single(report.cases[0], assumptions))
    else:
        rows.extend(_compare(report.cases, assumptions))
    return "\n".join(rows)
