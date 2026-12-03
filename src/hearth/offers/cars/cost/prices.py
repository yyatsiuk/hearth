"""Dated US averages from EIA public tables, plus the RepairPal model benchmark."""

import re
from collections.abc import Iterator
from datetime import date, datetime
from decimal import Decimal

from hearth.models import Document
from hearth.offers.cars.contracts import Batch, CarQuery, ReadTarget
from hearth.offers.cars.cost.models import EnergyKind
from hearth.offers.cars.official.common import RecordSource, batch, claim, ref, row

GAS_URL = "https://www.eia.gov/dnav/pet/pet_pri_gnd_dcus_nus_w.htm"
ELECTRIC_URL = "https://www.eia.gov/electricity/monthly/epm_table_grapher.php?t=epmt_5_6_a"
_REPAIR_BASE = "https://repairpal.com/reliability/"
_SLUG = r"[a-z0-9]+(?:-[a-z0-9]+)*"
_SERIES: dict[EnergyKind, str] = {
    "Regular Gasoline": "EMM_EPMR_PTE_NUS_DPG",
    "Midgrade Gasoline": "EMM_EPMM_PTE_NUS_DPG",
    "Premium Gasoline": "EMM_EPMP_PTE_NUS_DPG",
    "Diesel": "EMD_EPD2D_PTE_NUS_DPG",
}
_WEEK = re.compile(r"\d{1,2}/\d{1,2}/\d{2}")
_MONTH = re.compile(r"[A-Z][a-z]+ \d{4}")
_NUMBER = re.compile(r"\d{1,4}(?:\.\d{1,5})?")
_MONEY = r"([1-9][0-9]{0,2}(?:,[0-9]{3})*|[1-9][0-9]{3,})(?:\.00)?"


def _tables(markdown: str) -> Iterator[list[list[str]]]:
    table: list[list[str]] = []
    for raw in markdown.splitlines():
        line = raw.strip()
        if line.startswith("|") and line.endswith("|"):
            table.append([cell.strip() for cell in re.split(r"(?<!\\)\|", line[1:-1])])
        elif table:
            yield table
            table = []
    if table:
        yield table


def _period(token: str, pattern: re.Pattern[str], fmt: str) -> date | None:
    if pattern.fullmatch(token):
        try:
            return datetime.strptime(token, fmt).date()
        except ValueError:
            pass
    return None


def _latest(values: list[tuple[date, Decimal]]) -> Iterator[tuple[date, Decimal]]:
    if values:
        latest = max(when for when, _ in values)
        yield from ((when, amount) for when, amount in values if when == latest)


def _gas_rates(markdown: str) -> Iterator[tuple[EnergyKind, Decimal, date]]:
    if "Dollars per Gallon" not in markdown:
        return
    for table in _tables(markdown):
        for heading in table:
            if sum(_WEEK.fullmatch(cell) is not None for cell in heading) < 2:
                continue
            for record in table:
                if len(record) != len(heading):
                    continue
                for kind, series in _SERIES.items():
                    link = (
                        f"https://www.eia.gov/dnav/pet/hist/LeafHandler.ashx?n=PET&s={series}&f=W"
                    )
                    if f"]({link})" not in record[-1]:
                        continue
                    values = [
                        (when, Decimal(amount))
                        for token, amount in zip(heading, record, strict=True)
                        if (when := _period(token, _WEEK, "%m/%d/%y")) and _NUMBER.fullmatch(amount)
                    ]
                    for when, value in _latest(values):
                        yield kind, value, when


def _electric_rates(markdown: str) -> Iterator[tuple[EnergyKind, Decimal, date]]:
    if "Cents per Kilowatthour" not in markdown:
        return
    for table in _tables(markdown):
        if len(table) < 4:
            continue
        sectors, _, periods = table[:3]
        for record in table[3:]:
            if record[0] != "U.S. Total" or not len(record) == len(sectors) == len(periods):
                continue
            values = [
                (when, Decimal(amount) / 100)
                for sector, token, amount in zip(sectors, periods, record, strict=True)
                if sector == "Residential"
                and (when := _period(token, _MONTH, "%B %Y"))
                and _NUMBER.fullmatch(amount)
            ]
            for when, value in _latest(values):
                yield "Electricity", value, when


def _rates(q: CarQuery, target: ReadTarget, doc: Document) -> Batch:
    values = (
        _electric_rates(doc.markdown) if target.url == ELECTRIC_URL else _gas_rates(doc.markdown)
    )
    observed: dict[EnergyKind, set[tuple[Decimal, date]]] = {}
    for kind, amount, when in values:
        if amount > 0 and when <= doc.fetched_at.date():
            observed.setdefault(kind, set()).add((amount, when))
    rows = []
    for kind, options in observed.items():
        if len(options) != 1:
            continue
        ((amount, when),) = options
        unit = "USD/kWh, residential" if kind == "Electricity" else "USD/US gal"
        origin = ref(target, doc, f"U.S. {kind} · {unit}", when)
        rows.append(row(origin, kind, (claim(origin, "rate_usd", amount, "USD", unit),)))
    return batch(
        target,
        doc,
        rows,
        status="ok" if rows else "empty",
        reason="" if rows else "No unambiguous dated U.S. price in the EIA table.",
    )


def repairpal_url(make: str, model: str) -> str:
    path = "/".join(re.sub(r"[^a-z0-9]+", "-", s.casefold()).strip("-") for s in (make, model))
    return _REPAIR_BASE + path


def _repair_cost(q: CarQuery, target: ReadTarget, doc: Document) -> Batch:
    subject = f"{q.make} {q.model}"
    if (
        not q.make
        or not q.model
        or target.url != repairpal_url(q.make, q.model)
        or not re.search(rf"(?mi)^# {re.escape(subject)} Reliability Rating\s*$", doc.markdown)
    ):
        return batch(target, doc, status="empty", reason="RepairPal model identity unverified.")
    amounts = {
        Decimal(match[1].replace(",", ""))
        for match in re.finditer(
            rf"(?i)\baverage total annual cost for repairs and maintenance on a "
            rf"{re.escape(subject)} is \${_MONEY}(?=[,.\s]|$)(?![,.]\d)",
            doc.markdown.replace("**", ""),
        )
    }
    if len(amounts) != 1:
        return batch(
            target, doc, status="empty", reason="No unique model annual cost on RepairPal."
        )
    (amount,) = amounts
    evidence = ref(target, doc, "Average total annual cost for repairs and maintenance")
    return batch(
        target, doc, (row(evidence, "cost", (claim(evidence, "maintenance_usd", amount, "USD"),)),)
    )


EIA = RecordSource("eia", lambda url: url in {GAS_URL, ELECTRIC_URL}, lambda q: (), _rates)
REPAIRPAL = RecordSource(
    "repairpal",
    lambda url: bool(re.fullmatch(rf"{_REPAIR_BASE}{_SLUG}/{_SLUG}/?", url)),
    lambda q: (),
    _repair_cost,
)
