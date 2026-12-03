"""EPA model menus select configurations. A numbered vehicle record supplies ratings."""

import re
from collections.abc import Iterable
from decimal import Decimal
from urllib.parse import urlencode, urlsplit

from hearth.answers.data.tree import Data, parse
from hearth.models import Document
from hearth.offers.cars.contracts import Batch, CarQuery, Claim, ReadTarget, Ref, Row
from hearth.offers.cars.official.common import (
    DecodedTarget,
    RecordSource,
    batch,
    claim,
    label,
    matches_model,
    parameters,
    ref,
    row,
    single_year,
)
from hearth.offers.cars.official.economy_catalog import CATALOG, CatalogTarget, catalog_records

BASE = "https://www.fueleconomy.gov/ws/rest/vehicle/"
_MENU = BASE + "menu/options"
_ID = re.compile(r"[1-9][0-9]{0,6}")
_DRIVE = re.compile(r" (?:AWD|4WD|2WD|RWD|FWD)$", re.I)
_ENGINE = re.compile(r"\b([0-9](?:\.[0-9]{1,10})?)\s*L\b", re.I)


class _MenuSelection(ReadTarget):
    year: str
    make: str
    model: str
    description: str
    menu_ref: Ref


def _accepts(url: str) -> bool:
    if url == CATALOG:
        return True
    if url.partition("?")[0] == _MENU:
        p = parameters(url)
        return (
            "#" not in url
            and p.keys() == {"year", "make", "model"}
            and bool(re.fullmatch(r"(?:19|20)[0-9]{2}", p["year"]))
            and all(label(p[k]) for k in ("make", "model"))
        )
    return url.startswith(BASE) and bool(_ID.fullmatch(url[len(BASE) :]))


def _targets(q: CarQuery) -> Iterable[str]:
    if (
        q.kind == "facts"
        and q.effective_topic == "economy"
        and not q.vin
        and (year := single_year(q))
        and q.make
        and q.model
    ):
        yield _MENU + "?" + urlencode({"year": year, "make": q.make, "model": q.model})


def _scope(q: CarQuery, year: str, make: str, model: str) -> bool:
    return matches_model(q, year, make, model) or matches_model(
        q, year, make, _DRIVE.sub("", model)
    )


def _menu(q: CarQuery, t: ReadTarget, doc: Document, data: Data) -> Batch:
    p = parameters(t.url)
    if not _scope(q, p["year"], p["make"], p["model"]) or not isinstance(data, dict):
        raise ValueError("Wrong menu")
    items = data.get("menuItem")
    rows: list[Row] = []
    candidates: list[ReadTarget] = []
    seen: set[str] = set()
    for item in items if isinstance(items, list) else [items]:
        if not isinstance(item, dict) or not (description := label(item.get("text"))):
            raise ValueError("Missing variant")
        vehicle = item.get("value")
        if not isinstance(vehicle, str) or not _ID.fullmatch(vehicle) or vehicle in seen:
            raise ValueError("Invalid or ambiguous vehicle ID")
        seen.add(vehicle)
        r = ref(t, doc, f"menuItem {vehicle} · {description}")
        claims = [
            claim(r, "epa_id", vehicle),
            claim(r, "configuration", description),
            claim(r, "year", int(p["year"])),
            claim(r, "make", p["make"]),
            claim(r, "model", p["model"]),
        ]
        if engine := _ENGINE.search(description):
            claims.append(claim(r, "engine_l", Decimal(engine[1]), "L", description))
        rows.append(row(r, "menu/" + vehicle, claims))
        if not q.trim or _includes(description, q.trim):
            candidates.append(
                _MenuSelection(
                    source="epa",
                    url=BASE + vehicle,
                    role="record",
                    year=p["year"],
                    make=p["make"],
                    model=p["model"],
                    description=description,
                    menu_ref=r,
                )
            )
    if len(candidates) == 1:
        return batch(
            t,
            doc,
            rows,
            followups=tuple(candidates),
        )
    return batch(
        t,
        doc,
        rows,
        reason="Select an EPA configuration or supply its numbered vehicle URL.",
    )


def _includes(description: str, requested: str) -> bool:
    if (wanted_size := _ENGINE.fullmatch(requested)) and (offered := _ENGINE.search(description)):
        nominal = Decimal(offered[1])
        return Decimal(wanted_size[1]).quantize(nominal) == nominal
    normalized = " ".join(re.findall(r"[a-z0-9.]+", description.casefold()))
    wanted = " ".join(re.findall(r"[a-z0-9.]+", requested.casefold()))
    return bool(wanted and f" {wanted} " in f" {normalized} ")


def _ratings(data: dict[str, Data], t: ReadTarget, doc: Document, vehicle: str) -> list[Claim]:
    claims: list[Claim] = []
    for suffix, fuel_tag in (("08", "fuelType1"), ("A08", "fuelType2")):
        fuel = label(data.get(fuel_tag))
        electric = fuel == "Electricity"
        if not fuel or (
            not electric and not re.search(r"gasoline|diesel|ethanol|\be85\b", fuel, re.I)
        ):
            continue
        for mode, prefix in (("city", "city"), ("highway", "highway"), ("combined", "comb")):
            tag = prefix + suffix
            number = data.get(tag)
            if isinstance(number, str) and re.fullmatch(r"[1-9][0-9]{0,2}", number):
                r = ref(t, doc, f"vehicle {vehicle} · {tag} · {fuel_tag}")
                name = mode + "_mpg" if suffix == "08" else "alternate_" + mode + "_mpg"
                if electric:
                    claims.append(claim(r, name + "e", int(number), qualifier="MPGe"))
                else:
                    claims.append(claim(r, name, int(number), "MPG_US", fuel))
    return claims


_DRIVES = {
    "all-wheel drive": "AWD",
    "front-wheel drive": "FWD",
    "rear-wheel drive": "RWD",
    "4-wheel drive": "4WD",
    "part-time 4-wheel drive": "4WD",
    "2-wheel drive": "2WD",
}


def _drive_matches(data: dict[str, Data], expected: str) -> bool:
    drive = label(data.get("drive"))
    return drive is not None and _DRIVES.get(drive.casefold(), drive.upper()) == expected.upper()


def _vin_configuration(target: DecodedTarget, data: dict[str, Data]) -> bool:
    facts = {c.field: c.value for c in target.observations}
    raw_drive = str(facts.get("drivetrain", "")).split("/")[0].strip()
    drive = _DRIVES.get(raw_drive.casefold(), raw_drive.upper())
    engine, size = facts.get("engine_l"), data.get("displ")
    if (
        not isinstance(engine, Decimal)
        or not isinstance(size, str)
        or not re.fullmatch(r"\d{1,2}(?:\.\d{1,2})?", size)
    ):
        return False
    if facts.get("cylinders") and data.get("cylinders") != str(facts["cylinders"]):
        return False
    # Compare at the nominal displacement precision actually published by EPA.
    return _drive_matches(data, drive) and engine.quantize(Decimal(size)) == Decimal(size)


def _configuration(data: dict[str, Data]) -> str:
    parts = [
        value
        for tag in ("model", "trany", "drive", "fuelType1", "eng_dscr")
        if (value := label(data.get(tag)))
    ]
    drive = data.get("drive")
    if isinstance(drive, str):
        parts.append(_DRIVES.get(drive.casefold(), drive))
    displacement = data.get("displ")
    if isinstance(displacement, str):
        parts.append(displacement + " L")
    if data.get("tCharger") == "T":
        parts.append("Turbo")
    return " ".join(parts)


def _verify_menu(
    t: _MenuSelection, year: str, make: str, model: str, data: dict[str, Data]
) -> None:
    # The menu binds an ID to a model and engine. Require agreement on the detail read.
    spec = _configuration(data)
    if (
        t.year != year
        or t.make.casefold() != make.casefold()
        or _DRIVE.sub("", t.model).casefold() != _DRIVE.sub("", model).casefold()
    ):
        raise ValueError("Vehicle identity differs from the EPA menu")
    if (drive := _DRIVE.search(t.model)) and not _drive_matches(data, drive[0].strip()):
        raise ValueError("Drivetrain differs from the EPA menu")
    if engine := _ENGINE.search(t.description):
        size = data.get("displ")
        if (
            not isinstance(size, str)
            or not re.fullmatch(r"\d{1,2}(?:\.\d{1,2})?", size)
            or Decimal(size) != Decimal(engine[1])
        ):
            raise ValueError("Engine differs from the EPA menu")
    if "turbo" in t.description.casefold() and not _includes(spec, "Turbo"):
        raise ValueError("Turbo designation not confirmed by vehicle record")
    cylinders = re.search(r"\b(\d{1,2}) cyl\b", t.description, re.I)
    if cylinders and data.get("cylinders") != cylinders[1]:
        raise ValueError("Cylinder count differs from the EPA menu")


def _vehicle(q: CarQuery, t: ReadTarget, doc: Document, data: Data) -> Batch:
    vehicle = urlsplit(t.url).path.rsplit("/", 1)[-1]
    if not isinstance(data, dict) or data.get("id") != vehicle:
        raise ValueError("Wrong vehicle")
    year, make, model = (label(data.get(k)) for k in ("year", "make", "model"))
    if (
        not year
        or not re.fullmatch(r"[0-9]{4}", year)
        or not make
        or not model
        or not _scope(q, year, make, model)
        or (q.trim is not None and not _includes(_configuration(data), q.trim))
    ):
        raise ValueError("Missing or mismatched identity")
    if (
        (drive := _DRIVE.search(model))
        and data.get("drive")
        and not _drive_matches(data, drive[0].strip())
    ):
        raise ValueError("Drivetrain contradicts the EPA model")
    if isinstance(t, _MenuSelection):
        _verify_menu(t, year, make, model, data)
    r = ref(t, doc, f"vehicle {vehicle}")
    claims = [
        claim(r, "epa_id", vehicle),
        claim(r, "year", int(year)),
        claim(r, "make", make),
        claim(r, "model", model),
    ]
    for tag, field in (
        ("trany", "transmission"),
        ("drive", "drivetrain"),
        ("fuelType1", "fuel"),
        ("fuelType2", "alternate_fuel"),
    ):
        if value := label(data.get(tag)):
            claims.append(claim(ref(t, doc, f"vehicle {vehicle} · {tag}"), field, value))
    displacement = data.get("displ")
    if isinstance(displacement, str) and re.fullmatch(r"[0-9]{1,2}(?:\.[0-9]{1,2})?", displacement):
        claims.append(
            claim(ref(t, doc, f"vehicle {vehicle} · displ"), "engine_l", Decimal(displacement), "L")
        )
    ratings = _ratings(data, t, doc, vehicle)
    complete = any(
        {c.field for c in ratings} >= {f"{mode}_{unit}" for mode in ("city", "highway", "combined")}
        for unit in ("mpg", "mpge")
    )
    record = row(r, vehicle, [*claims, *ratings])
    if isinstance(t, _MenuSelection):
        record = record.model_copy(update={"refs": (r, t.menu_ref)})
    return batch(
        t,
        doc,
        [record],
        status="ok" if complete else "partial",
        reason=""
        if complete
        else "The selected fuel lacks a complete set of supported MPG ratings.",
    )


def _matches_observations(t: ReadTarget, data: dict[str, str]) -> bool:
    if not isinstance(t, CatalogTarget):
        return True
    facts = {c.field: c.value for c in t.observations}
    engine = facts.get("engine_l")
    if isinstance(engine, Decimal) and not _includes(data.get("displ", "") + " L", f"{engine} L"):
        return False
    if (cylinders := facts.get("cylinders")) and str(cylinders) != data.get("cylinders"):
        return False
    drive = str(facts.get("drivetrain", "")).split("/")[0].strip()
    expected = _DRIVES.get(drive.casefold(), drive.upper())
    if expected in _DRIVES.values() and not _drive_matches(dict(data), expected):
        return False
    propulsion = str(facts.get("propulsion", "")).upper()
    if "BEV" in propulsion:
        return data.get("fuelType1") == "Electricity"
    hybrid = "Plug-in Hybrid" if "PHEV" in propulsion else "Hybrid" if "HEV" in propulsion else None
    return hybrid is None or data.get("atvType") == hybrid


def _read_catalog(q: CarQuery, t: ReadTarget, doc: Document) -> Batch:
    rows = []
    for data in catalog_records(doc, q):
        if not _matches_observations(t, data):
            continue
        identifier = data["id"]
        r = ref(t, doc, f"EPA configuration {identifier}")
        fields = [claim(r, "configuration", data["model"])]
        for name, key in (
            ("transmission", "trany"),
            ("drivetrain", "drive"),
            ("fuel", "fuelType1"),
            ("engine_l", "displ"),
            ("cylinders", "cylinders"),
        ):
            if value := label(data.get(key)):
                if name == "engine_l" and re.fullmatch(r"[0-9]{1,2}(?:\.[0-9]{1,2})?", value):
                    fields.append(claim(r, name, Decimal(value), "L"))
                elif name == "cylinders" and value.isdigit():
                    fields.append(claim(r, name, int(value), "count"))
                elif name not in {"engine_l", "cylinders"}:
                    fields.append(claim(r, name, value))
        fields.extend(_ratings(dict(data), t, doc, identifier))
        if any(c.field in {"combined_mpg", "combined_mpge"} for c in fields):
            rows.append(row(r, identifier, fields))
    return batch(
        t,
        doc,
        rows,
        status="ok" if rows else "empty",
        reason="" if rows else "No EPA configuration matched the known model and trim.",
    )


def _read(q: CarQuery, t: ReadTarget, doc: Document) -> Batch:
    if t.url == CATALOG:
        return _read_catalog(q, t, doc)
    parsed = parse(doc.markdown.strip(), "xml")
    if q.effective_topic != "economy" or parsed is None or not isinstance(parsed[0], dict):
        raise ValueError("Invalid vehicle XML")
    tree = parsed[0]
    if t.url.startswith(_MENU + "?"):
        return _menu(q, t, doc, tree.get("menuItems"))
    vehicle = tree.get("vehicle")
    if isinstance(t, DecodedTarget):
        if not isinstance(vehicle, dict) or not _vin_configuration(t, vehicle):
            return batch(
                t,
                doc,
                status="partial",
                reason="The decoded VIN did not verify this EPA engine and drivetrain.",
            )
        return _vehicle(q, t.original_target, doc, vehicle)
    return _vehicle(q, t, doc, vehicle)


EPA = RecordSource("epa", _accepts, _targets, _read)
