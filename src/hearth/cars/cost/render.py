"""Compact Markdown for an ownership estimate or a side-by-side comparison."""

from decimal import Decimal
from zoneinfo import ZoneInfo

from hearth.cars.contracts import Ref
from hearth.cars.cost.curve import MIN_COHORT
from hearth.cars.cost.models import Assumptions, CostKind, CostLine, CostReport, VehicleCost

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
}
_ORDER: tuple[CostKind, ...] = (
    "Fuel",
    "Electricity",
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
    return f"{_references(line.source)}. {_text(line.basis)}"


def _coverage(case: VehicleCost) -> str:
    issues = []
    for item in case.coverage:
        if item.status == "ok" or (
            item.status == "partial"
            and item.source in _SOURCES
            and any(ref.url == item.url for ref in case.listings_sources)
        ):
            continue
        name = _SOURCES.get(item.source, item.source)
        when = f" {item.read_at.astimezone(_PACIFIC).date()}" if item.read_at else ""
        label = _text(item.reason.rstrip("."))
        issues.append(f"[{name}]({item.url}){when} {label}")
    return " · ".join(dict.fromkeys(issues))


def _curve(case: VehicleCost, assumptions: Assumptions) -> str:
    curve = case.curve
    if curve is None:
        return ""
    start = curve.as_of_year - case.vehicle.year if case.vehicle else 0
    end = start + assumptions.years
    candidates = sorted(
        curve.points,
        key=lambda p: (p.age not in {start, end}, p.median_ask is None, p.age),
    )
    snippets = []
    for point in sorted(candidates[:4], key=lambda p: p.age):
        ask = _money(point.median_ask) if point.median_ask is not None else "withheld"
        drop = (
            f", next-year drop {_money(point.drop_usd)} ({point.drop_pct:.1f}%)"
            if point.drop_usd is not None and point.drop_pct is not None
            else ""
        )
        snippets.append(f"age {point.age} {ask} (n={point.count}){drop}")
    sweet = (
        f"age {curve.sweet_spot_age} (two drops at most half the prior loss)"
        if curve.sweet_spot_age is not None
        else "undetermined"
    )
    more = f" · {len(candidates) - 4} more cohorts in JSON" if len(candidates) > 4 else ""
    return (
        f"Median asks ({curve.as_of_year} minus model year, min n={MIN_COHORT}) · "
        f"{' · '.join(snippets)}{more}. Sweet spot {sweet}. Mixed configurations. "
        f"{_references(case.listings_sources)}"
    )


def _details(case: VehicleCost, assumptions: Assumptions, *, curve: bool) -> list[str]:
    omissions = f"Not included — {', '.join(case.omitted)}."
    if "Depreciation" in case.omitted and case.curve:
        omissions += f" Depreciation needs both age cohorts with n≥{MIN_COHORT}."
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
        f"| {line.name} | {_money(line.period_usd)} | {_money(line.period_usd / year)} "
        f"| {_line_source(line)} |"
        for line in case.lines
    )
    if (total := case.total_usd) is not None:
        label = "Partial total" if case.omitted else "Total"
        table.append(
            f"| **{label}** | **{_money(total)}** | **{_money(total / year)}** | Rows above |"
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
            f"{_money(line.period_usd)} / {_money(line.period_usd / year)}. {_line_source(line)}"
            if (line := lines.get(kind))
            else "—"
            for lines in indexed
        ]
        table.append(f"| {kind} | " + " | ".join(cells) + " |")
    totals = [
        f"{_money(total)} / {_money(total / year)}"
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
