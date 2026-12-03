"""Independently authored synthetic inputs in the public source's document shape."""

import base64
import json
import re
from pathlib import Path
from urllib.parse import urlencode

from panel import Probe, route_key

from hearth.models import ContentType, Document, Status
from hearth.offers.cars.contracts import CarQuery, ReadTarget

_LINK = re.compile(r"\]\((https://[^()\s]+)\)")
# Reconstruct these failure shapes solely for offline coverage checks.
_REFUSAL_FIXTURES = frozenset({"edmunds", "statvin"})


# This synthetic panel reuses the authored inventory cards at these three filtered
# addresses. A ledger capture from the old national inventory address is not equivalent.
_C01 = CarQuery(
    kind="listings",
    make="Toyota",
    model="Camry",
    years=(2019, 2022),
    zip="98101",
    radius_mi=50,
    price_usd=(10000, 25000),
    miles=(25000, 80000),
    market="used",
)
_CARVANA_FILTERS = (
    b'{"filters":{"makes":[{"name":"Toyota","parentModels":[{"name":"Camry"}]}],'
    b'"year":{"min":2019,"max":2022},"price":{"min":10000,"max":25000},'
    b'"mileage":{"min":25000,"max":80000}}}'
)
_C01_INVENTORY = {
    "lithia": route_key(
        "https://www.lithia.com/used-inventory/index.htm?make=Toyota&model=Camry"
        "&geoZip=98101&geoRadius=50&year=2019-2022&internetPrice=10000-25000&odometer=25000-80000"
    ),
    "carmax": route_key(
        "https://www.carmax.com/cars/toyota/camry?year=2019-2022&price=25000"
        "&mileage=80000&location=seattle+wa"
    ),
    "carvana": route_key(
        "https://www.carvana.com/cars/filters?"
        + urlencode({"cvnaid": base64.b64encode(_CARVANA_FILTERS).decode("ascii")})
    ),
}


# C18 follows each listing with a search near the subject. Both year windows
# include the 2021 Camry on the authored comparison card.
_C18_INVENTORY = {
    route_key(
        "https://www.autotempest.com/results?make=toyota&model=camry&zip=98037&radius=200"
        f"&minyear={low}&maxyear={high}"
    )
    for low, high in ((2016, 2022), (2019, 2025))
}


def filtered_fixture(
    q: CarQuery | None, target: ReadTarget, probes: dict[str, Probe]
) -> Probe | None:
    if q is None or target.role != "inventory" or not (original := probes.get(target.source)):
        return None
    route = route_key(target.url)
    if q == _C01 and _C01_INVENTORY.get(target.source) == route:
        return original.model_copy(update={"requested": target.url, "landed": target.url})
    if q.kind == "compare" and target.source == "autotempest" and route in _C18_INVENTORY:
        return original.model_copy(
            update={"id": "autotempest_compare", "requested": target.url, "landed": target.url}
        )
    return None


def _complaints() -> str:
    entries: list[dict[str, int | str | list[dict[str, str]]]] = []
    groups = (
        ("FORWARD COLLISION AVOIDANCE", 199),
        ("STEERING", 134),
        ("FUEL SYSTEM, GASOLINE", 130),
        ("ELECTRICAL SYSTEM", 130),
        ("ENGINE", 130),
        ("SERVICE BRAKES", 130),
        ("POWER TRAIN", 130),
        ("UNKNOWN OR OTHER", 130),
    )
    for component, count in groups:
        for index in range(count):
            example = component == "STEERING" and index == count - 1
            entries.append(
                {
                    "odiNumber": 11773091 if example else 11000000 + len(entries),
                    "dateComplaintFiled": "10/22/2026" if example else "02/08/2024",
                    "dateOfIncident": "10/22/2026" if example else "02/02/2024",
                    "components": component,
                    "summary": "Synthetic example of intermittent behavior.",
                    "products": [
                        {
                            "type": "VEHICLE",
                            "productMake": "HONDA",
                            "productModel": "CR-V",
                            "productYear": "2019",
                        }
                    ],
                }
            )
    return json.dumps({"count": len(entries), "results": entries})


def _body(probe: Probe, root: Path) -> tuple[str, ContentType] | None:
    synthetic = _generated_body(probe.id)
    if synthetic is not None:
        return synthetic
    sources: tuple[tuple[str, ContentType], ...] = (
        ("md", "adapter" if probe.id == "recalls" else "html"),
        ("json", "json"),
        ("xml", "xml"),
    )
    for extension, content_type in sources:
        path = root / f"{probe.id}.{extension}"
        if path.is_file():
            return path.read_text(encoding="utf-8"), content_type
    return None


def _generated_body(probe_id: str) -> tuple[str, ContentType] | None:
    if probe_id == "inv_data":
        return "", "html"
    if probe_id == "complaints":
        return _complaints(), "json"
    if probe_id in _REFUSAL_FIXTURES:
        return "Access denied", "html"
    return None


def synthetic_document(target: ReadTarget, probe: Probe, root: Path) -> Document | None:
    body = _body(probe, root)
    if body is None:
        return None
    text, content_type = body
    status: Status = "blocked" if probe.id in _REFUSAL_FIXTURES else "ok"
    return Document(
        url=target.url,
        final_url=probe.landed,
        status=status,
        markdown=text,
        title=text.splitlines()[0].removeprefix("# ") if text.startswith("# ") else None,
        content_type=content_type,
        tier="adapter" if probe.id == "recalls" else "browser",
        links=tuple(dict.fromkeys(_LINK.findall(text))),
        http_status=probe.http_status if probe.id != "inv_data" else 200,
        fetched_at=probe.at,
    )
