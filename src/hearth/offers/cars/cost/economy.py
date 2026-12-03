"""Resolve an exact EPA configuration and keep energy prices on the same fuel basis."""

import re
from dataclasses import dataclass
from decimal import Decimal

from hearth.answers.data.tree import Data, parse
from hearth.offers.cars.analysis.evidence import label, numeric
from hearth.offers.cars.contracts import CarQuery, Coverage, ReadTarget, Ref, Row
from hearth.offers.cars.cost.models import Assumptions, CostLine, EnergyKind, Vehicle
from hearth.offers.cars.cost.prices import EIA, ELECTRIC_URL, GAS_URL
from hearth.offers.cars.cost.reader import failure, fetch
from hearth.offers.cars.official.common import label as official_label
from hearth.offers.cars.official.economy import BASE, EPA
from hearth.offers.cars.official.economy_catalog import catalog_records, catalog_target
from hearth.offers.cars.official.vpic import VPIC
from hearth.offers.cars.service import Read

_NUMBERED = re.compile(re.escape(BASE) + r"[1-9][0-9]{0,6}")
_DRIVE = {
    "all-wheel drive": "awd",
    "front-wheel drive": "fwd",
    "rear-wheel drive": "rwd",
    "4-wheel drive": "4wd",
    "part-time 4-wheel drive": "4wd",
    "2-wheel drive": "2wd",
    "4x4": "4wd",
}
_FUELS: dict[str, EnergyKind] = {
    "regular gasoline": "Regular Gasoline",
    "midgrade gasoline": "Midgrade Gasoline",
    "premium gasoline": "Premium Gasoline",
    "diesel": "Diesel",
    "electricity": "Electricity",
}
_DRIVE_TAIL = re.compile(r" (?:AWD|FWD|RWD|4WD|2WD)$", re.I)
_CONFIG_TAIL = re.compile(
    r"(?: (?:long range|standard range(?: plus)?|performance|dual motor|"
    r"plug-in hybrid|hybrid|awd|fwd|rwd|4wd|2wd|pickup|electric))+$",
    re.I,
)


@dataclass(frozen=True, slots=True)
class Rating:
    kind: EnergyKind
    amount: Decimal
    source: Ref


@dataclass(frozen=True, slots=True)
class DecodedVIN:
    record: Row
    fuel: str | None


@dataclass(frozen=True, slots=True)
class Selection:
    vehicle: Vehicle | None
    configuration: str | None = None
    rating: Rating | None = None
    coverage: tuple[Coverage, ...] = ()
    note: str | None = None
    configuration_source: Ref | None = None
    alternatives: tuple[tuple[str, Rating], ...] = ()


def is_vehicle_url(url: str) -> bool:
    return _NUMBERED.fullmatch(url) is not None


def subject(q: CarQuery) -> Vehicle | None:
    if q.years and (year := q.years[0]) is not None and year == q.years[1] and q.make and q.model:
        return Vehicle(year=year, make=q.make, model=q.model)
    return None


def _tokens(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9.]+", text.casefold()))


def _same_model(expected: str, actual: str) -> bool:
    normalized = _tokens(expected)
    base = _CONFIG_TAIL.sub("", actual)
    return normalized in {_tokens(actual), _tokens(base), _tokens(_DRIVE_TAIL.sub("", actual))} or (
        # NHTSA and EPA use different spelling for the same Ford pickup line.
        expected.casefold() == "f-150" and base.casefold() == "f150"
    )


def _record_model(model: str) -> str:
    # Use model-line names for guides/listings; keep powertrain in the EPA configuration.
    if re.fullmatch(r"F150 Pickup(?: [24]WD)?", model, re.I):
        return "F-150"
    shortened = _CONFIG_TAIL.sub("", model)
    return shortened or model


def _detail(
    expected: Vehicle | None, query: CarQuery, target: ReadTarget, data: dict[str, Data]
) -> Vehicle | None:
    year, make, model = (official_label(data.get(tag)) for tag in ("year", "make", "model"))
    if (
        not year
        or not re.fullmatch(r"(?:19|20)\d\d", year)
        or not make
        or not model
        or data.get("id") != target.url.rsplit("/", 1)[-1]
        or (query.years is not None and query.years != (int(year), int(year)))
        or (query.make and query.make.casefold() != make.casefold())
        or (query.model and not _same_model(query.model, model))
    ):
        return None
    if expected and (
        expected.year != int(year)
        or expected.make.casefold() != make.casefold()
        or not _same_model(expected.model, model)
    ):
        return None
    return Vehicle(year=int(year), make=make, model=_record_model(model))


def _vin_matches(vin: DecodedVIN, data: dict[str, Data]) -> bool:
    drive = (label(vin.record, "drivetrain") or "").split("/")[0].strip()
    epa_drive = (official_label(data.get("drive")) or "").casefold()
    if not drive or not epa_drive or _DRIVE.get(drive, drive) != _DRIVE.get(epa_drive, epa_drive):
        return False
    fuel = (vin.fuel or "").casefold()
    epa_fuel = str(data.get("fuelType1")).casefold()
    if epa_fuel == "electricity":
        return fuel in {"electric", "electricity"}
    if fuel and fuel not in epa_fuel:
        return False
    engine = numeric(vin.record, "engine_l", "L")
    cylinders = numeric(vin.record, "cylinders", "count")
    size = data.get("displ")
    return (
        engine is not None
        and cylinders is not None
        and str(cylinders) == data.get("cylinders")
        and isinstance(size, str)
        and bool(re.fullmatch(r"[0-9]{1,2}(?:\.[0-9]{1,2})?", size))
        and engine.quantize(Decimal(size)) == Decimal(size)
    )


async def _decode(q: CarQuery, read: Read) -> tuple[Vehicle | None, DecodedVIN | Coverage]:
    query = CarQuery(
        kind="facts",
        topic="decode",
        vin=q.vin,
        make=q.make,
        model=q.model,
        years=q.years,
        trim=q.trim,
    )
    (target,) = VPIC.targets(query)
    doc = await fetch(read, target)
    if isinstance(doc, Coverage):
        return None, doc
    batch = VPIC.parse(query, target, doc)
    if not batch.rows:
        return None, batch.coverage[0]
    (decoded,) = batch.rows
    attrs = {item.field: item.value for item in decoded.claims}
    parsed = parse(doc.markdown, "json")
    records = parsed[0].get("Results") if parsed and isinstance(parsed[0], dict) else None
    fuel = (
        official_label(records[0].get("FuelTypePrimary"))
        if isinstance(records, list) and len(records) == 1 and isinstance(records[0], dict)
        else None
    )
    vehicle = Vehicle.model_validate({key: attrs[key] for key in ("year", "make", "model")})
    return vehicle, DecodedVIN(record=decoded, fuel=fuel)


async def _menu(
    q: CarQuery, read: Read, explicit: ReadTarget | None
) -> tuple[ReadTarget | None, Coverage | None, str | None]:
    targets = EPA.targets(q)
    if not targets:
        return None, None, "Supply the exact EPA model name or a numbered FuelEconomy.gov URL."
    (target,) = targets
    doc = await fetch(read, target)
    if isinstance(doc, Coverage):
        return None, doc, None
    batch = EPA.parse(q, target, doc)
    if not batch.rows:
        return None, batch.coverage[0], "Supply the exact EPA model name or numbered vehicle URL."
    if len(batch.followups) == 1 and (not explicit or explicit.url == batch.followups[0].url):
        return batch.followups[0], None, None
    options = ", ".join(f"{label(r, 'epa_id')} {label(r, 'configuration')}" for r in batch.rows[:3])
    note = (
        f"EPA configuration unresolved. Select a numbered vehicle URL. Options include {options}."
    )
    return None, failure(target, "partial", "EPA configuration unresolved.", doc), note


def _rating(data: dict[str, Data], origin: Ref) -> tuple[Rating | None, str | None]:
    if data.get("atvType") == "Plug-in Hybrid" or data.get("fuelType2") == "Electricity":
        return None, "Plug-in hybrid energy needs a charging and gasoline mileage split."
    kind = _FUELS.get(str(data.get("fuelType1")).casefold())
    if kind is None:
        return None, "No supported official price for the EPA primary fuel."
    tag = "combE" if kind == "Electricity" else "comb08"
    value = data.get(tag)
    if not isinstance(value, str) or not re.fullmatch(r"[1-9]\d{0,2}(?:\.\d{1,5})?", value):
        return None, "The EPA record lacks the required combined energy rating."
    evidence = origin.model_copy(update={"locator": f"{origin.locator} · {tag} · fuelType1"})
    return Rating(kind=kind, amount=Decimal(value), source=evidence), None


async def resolve_vehicle(q: CarQuery, read: Read) -> Selection:
    expected = subject(q)
    vin = None
    if q.vin:
        expected, decoded = await _decode(q, read)
        if isinstance(decoded, Coverage):
            return Selection(expected, coverage=(decoded,))
        vin = decoded
    explicit = next((url for url in q.urls or () if is_vehicle_url(url)), None)
    target = ReadTarget(source="epa", url=explicit, role="record") if explicit else None
    menu = None
    if target is None or vin is not None:
        if expected is None:
            return Selection(None, note="Use one model year, make and model, a VIN, or an EPA URL.")
        trim = (
            q.trim
            if not vin and q.trim and f" {_tokens(q.trim)} " not in f" {_tokens(expected.model)} "
            else None
        )
        menu = CarQuery(
            kind="facts",
            topic="economy",
            make=expected.make,
            model=expected.model,
            trim=trim,
            years=(expected.year, expected.year),
        )
        target, unavailable, note = await _menu(menu, read, target)
        if target is None:
            return Selection(expected, coverage=(unavailable,) if unavailable else (), note=note)
    return await _selected(q, read, target, expected, menu, vin)


async def _selected(
    q: CarQuery,
    read: Read,
    target: ReadTarget,
    expected: Vehicle | None,
    menu: CarQuery | None,
    vin: DecodedVIN | None,
) -> Selection:
    doc = await fetch(read, target)
    if isinstance(doc, Coverage):
        return Selection(expected, coverage=(doc,))
    parsed = parse(doc.markdown.strip(), "xml")
    data = parsed[0].get("vehicle") if parsed and isinstance(parsed[0], dict) else None
    if (
        not isinstance(data, dict)
        or not (vehicle := _detail(expected, q, target, data))
        or (menu is not None and not EPA.parse(menu, target, doc).rows)
        or (vin is not None and not _vin_matches(vin, data))
    ):
        issue = failure(
            target, "partial", "EPA record did not verify the exact configuration.", doc
        )
        return Selection(expected, coverage=(issue,))
    parts = [part for tag in ("model", "drive") if (part := official_label(data.get(tag)))]
    if (
        (displ := data.get("displ"))
        and isinstance(displ, str)
        and re.fullmatch(r"[0-9]{1,2}(?:\.[0-9]{1,2})?", displ)
    ):
        parts.append(f"{displ} L")
    if transmission := official_label(data.get("trany")):
        parts.append(transmission)
    description = ", ".join(parts)
    if menu is None and q.trim:
        normalized = f" {_tokens(description)} "
        if f" {_tokens(q.trim)} " not in normalized:
            issue = failure(
                target, "partial", "Requested trim is unverified by this EPA record.", doc
            )
            return Selection(vehicle, coverage=(issue,))
    origin = Ref(
        source=target.source, url=target.url, read_at=doc.fetched_at, locator="EPA vehicle"
    )
    rating, note = _rating(data, origin)
    return Selection(vehicle, description, rating, note=note, configuration_source=origin)


async def resolve_cost_vehicle(q: CarQuery, read: Read) -> Selection:
    if q.vin or any(is_vehicle_url(url) for url in q.urls or ()):
        return await resolve_vehicle(q, read)
    model = subject(q)
    target = catalog_target()
    doc = await fetch(read, target)
    if isinstance(doc, Coverage):
        return Selection(model, coverage=(doc,))
    alternatives = []
    notes = set()
    for record in catalog_records(doc, q):
        origin = Ref(
            source=target.source,
            url=target.url,
            read_at=doc.fetched_at,
            locator=f"EPA configuration {record['id']}",
        )
        amount, note = _rating(dict(record), origin)
        if amount:
            description = record["model"]
            if size := record.get("displ"):
                description += f" {size} L"
            alternatives.append((description, amount))
        elif note:
            notes.add(note)
    if not alternatives and not notes:
        notes.add("No EPA configuration matched the known model and trim.")
    return Selection(model, note=" ".join(sorted(notes)) or None, alternatives=tuple(alternatives))


async def energy_cost(
    q: CarQuery, read: Read, rating: Rating, assumptions: Assumptions
) -> tuple[CostLine | None, Coverage | None]:
    electric = rating.kind == "Electricity"
    target = ReadTarget(source=EIA.key, url=ELECTRIC_URL if electric else GAS_URL, role="record")
    doc = await fetch(read, target)
    if isinstance(doc, Coverage):
        return None, doc
    for row in EIA.parse(q, target, doc).rows:
        if row.key != f"eia/{rating.kind}" or (rate := numeric(row, "rate_usd", "USD")) is None:
            continue
        miles = assumptions.years * assumptions.miles_per_year
        units = miles * rating.amount / 100 if electric else miles / rating.amount
        unit = "kWh/100 mi" if electric else "mpg combined"
        price_unit = "kWh residential" if electric else "US gal"
        name = "Electricity" if electric else "Fuel"
        return CostLine(
            name=name,
            period_usd=units * rate,
            source=(rating.source, *row.refs),
            basis=f"{rating.amount} {unit}, ${rate}/{price_unit}, U.S. {rating.kind.lower()}.",
        ), None
    return None, failure(target, "empty", f"No dated U.S. {rating.kind.lower()} price.", doc)
