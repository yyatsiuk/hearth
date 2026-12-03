"""Identity from the publisher's clean flat VIN decode."""

import re
from collections.abc import Iterable
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr

from hearth.models import Document
from hearth.offers.cars.contracts import Batch, CarQuery, ReadTarget
from hearth.offers.cars.official.common import (
    RecordSource,
    batch,
    claim,
    decoded_target,
    label,
    matches_model,
    ref,
    row,
)
from hearth.offers.cars.official.economy import EPA
from hearth.offers.cars.official.nhtsa import NHTSA
from hearth.offers.cars.official.safety import IIHS
from hearth.offers.cars.vin import normalize_vin

BASE = "https://vpic.nhtsa.dot.gov/api/vehicles/DecodeVinValues/"
_ROUTE = re.compile(re.escape(BASE) + r"([A-HJ-NPR-Z0-9]{17})\?format=json")


class _Decode(BaseModel):
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)
    vin: StrictStr = Field(alias="VIN")
    error: StrictStr = Field(alias="ErrorCode")
    year: StrictStr | StrictInt = Field(alias="ModelYear")
    make: StrictStr = Field(alias="Make")
    model: StrictStr = Field(alias="Model")
    trim: StrictStr | None = Field(None, alias="Trim")
    series: StrictStr | None = Field(None, alias="Series")
    plant_country: StrictStr | None = Field(None, alias="PlantCountry")
    propulsion: StrictStr | None = Field(None, alias="ElectrificationLevel")
    engine_model: StrictStr | None = Field(None, alias="EngineModel")
    body: StrictStr | None = Field(None, alias="BodyClass")
    displacement: StrictStr | None = Field(None, alias="DisplacementL")
    drive: StrictStr | None = Field(None, alias="DriveType")
    cylinders: StrictStr | StrictInt | None = Field(None, alias="EngineCylinders")
    doors: StrictStr | StrictInt | None = Field(None, alias="Doors")
    plant_city: StrictStr | None = Field(None, alias="PlantCity")


class _Reply(BaseModel):
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)
    count: StrictInt = Field(alias="Count", ge=1, le=1)
    results: tuple[_Decode] = Field(alias="Results")


def _accepts(url: str) -> bool:
    m = _ROUTE.fullmatch(url)
    return bool(m and normalize_vin(m[1]))


def _targets(q: CarQuery) -> Iterable[str]:
    if q.kind == "facts" and q.vin:
        yield f"{BASE}{q.vin}?format=json"


def _safety_config(v: _Decode) -> str | None:
    body = (v.body or "").upper()
    if "(SUV)" in body:
        body = "SUV"
    drive = (v.drive or "").split("/")[0].strip().upper()
    if body in {"SUV", "SEDAN", "COUPE", "VAN", "WAGON", "PICKUP"} and drive in {
        "AWD",
        "RWD",
        "FWD",
        "4WD",
        "2WD",
    }:
        return f"{body} {drive}"
    return None


def _read(q: CarQuery, t: ReadTarget, doc: Document) -> Batch:
    match = _ROUTE.fullmatch(t.url)
    assert match
    (v,) = _Reply.model_validate_json(doc.markdown).results
    vin = normalize_vin(v.vin)
    if (
        q.kind != "facts"
        or v.error.strip() != "0"
        or vin is None
        or vin != match[1]
        or (q.vin and q.vin != vin)
        or not label(v.make)
        or not label(v.model)
        or (
            q.trim is not None
            and q.effective_topic == "decode"
            and q.trim.casefold() != (v.trim or "").casefold()
        )
        or not re.fullmatch(r"(?:18|19|20)[0-9]{2}", str(v.year))
        or not matches_model(q, str(v.year), v.make, v.model)
    ):
        raise ValueError("Incomplete or conflicting decode")
    r = ref(t, doc, "Results[0] · matching VIN and ErrorCode 0")
    claims = [
        claim(r, "vin", vin),
        claim(r, "year", int(v.year)),
        claim(r, "make", v.make),
        claim(r, "model", v.model),
    ]
    optional = {
        "trim": ("Trim", v.trim),
        "series": ("Series", v.series),
        "plant_country": ("PlantCountry", v.plant_country),
        "engine_model": ("EngineModel", v.engine_model),
        "propulsion": ("ElectrificationLevel", v.propulsion),
        "body": ("BodyClass", v.body),
        "drivetrain": ("DriveType", v.drive),
        "plant_city": ("PlantCity", v.plant_city),
    }
    for field, (name, value) in optional.items():
        if text := label(value):
            claims.append(claim(ref(t, doc, f"Results[0].{name}"), field, text))
    for field, name, number in (
        ("cylinders", "EngineCylinders", v.cylinders),
        ("doors", "Doors", v.doors),
    ):
        if number is not None and re.fullmatch(r"[1-9][0-9]?", str(number)):
            claims.append(claim(ref(t, doc, f"Results[0].{name}"), field, int(number), "count"))
    if v.displacement and re.fullmatch(r"\d{1,2}(?:\.\d{1,10})?", v.displacement):
        claims.append(
            claim(ref(t, doc, "Results[0].DisplacementL"), "engine_l", Decimal(v.displacement), "L")
        )
    followups: tuple[ReadTarget, ...] = ()
    if q.effective_topic != "decode":
        config = q.trim
        if q.effective_topic in {"safety", "investigations"} and (observed := _safety_config(v)):
            if q.trim and q.trim.upper() not in {
                observed,
                *observed.split(),
                (v.trim or "").upper(),
            }:
                raise ValueError("Configuration differs from VIN decode")
            config = observed
        decoded = q.model_copy(
            update={
                "vin": None,
                "trim": config,
                "make": v.make,
                "model": v.model,
                "years": (int(v.year), int(v.year)),
            }
        )
        targets = NHTSA.targets(decoded) + EPA.targets(decoded) + IIHS.targets(decoded)
        followups = tuple(decoded_target(u, decoded, vin, r, tuple(claims)) for u in targets)
    return batch(t, doc, [row(r, vin, claims)], followups=followups)


VPIC = RecordSource("vpic", _accepts, _targets, _read)
