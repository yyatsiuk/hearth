"""Load the panel and dated ledger without modifying either input."""

import csv
from datetime import datetime
from pathlib import Path
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from hearth.cars.contracts import CarQuery, ReadTarget

Mode = Literal["live", "snapshot", "stable"]
Scalar = str | int | float | bool | None
GoldValue = Scalar | list[Scalar]
PLAN = Path.home() / ".hearth" / "research" / "cars-plan"

_ALIASES = {
    "cars": "cars_com",
    "bat_live": "bat",
    "cab": "cars_bids",
    "cab_sold": "cars_bids",
    "history_lot": "autoauctionhistory",
    "sale_archive": "autoauctionhistory",
    "ownership": "caredge",
    "recalls": "nhtsa",
    "complaints": "nhtsa",
    "safety": "nhtsa",
    "investigations": "nhtsa",
    "inv_layout": "nhtsa",
    "inv_data": "nhtsa",
}
FAMILIES = {
    "marketplaces": (
        "autotempest autolist autotrader truecar cargurus cars_com iseecars carsforsale"
    ),
    "classifieds": "hemmings craigslist",
    "dealers": "lithia autonation",
    "retailers": "carmax carvana",
    "enthusiast": "bat cars_bids classic",
    "salvage": "copart iaa bidcars autoauctionhistory statvin bidfax bidhistory salvagesale "
    "salvagebid abetter",
    "official": "vpic nhtsa epa iihs",
    "history": "carfax autocheck nmvtis",
    "guides": "kbb caredge edmunds",
    "manufacturers": "honda tesla subaru toyota ford",
}
FAMILY = {key: family for family, keys in FAMILIES.items() for key in keys.split()}


def source_key(probe: str) -> str:
    return _ALIASES.get(
        probe,
        probe.removesuffix("_detail")
        .removesuffix("_offers")
        .removesuffix("_lot")
        .removesuffix("_price")
        .removesuffix("_menu"),
    )


def url_key(url: str) -> str:
    return ReadTarget(source="eval", url=url, role="record").url


def route_key(url: str) -> str:
    """Match a publisher's same selector when its query pairs have been reordered."""
    parts = urlsplit(url_key(url))
    pairs = sorted(parse_qsl(parts.query, keep_blank_values=True))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(pairs), parts.fragment))


class Spec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Gold(Spec):
    probe: str
    locator: str
    expect: dict[str, GoldValue]


class Case(Spec):
    id: str = Field(pattern=r"^C\d{2}$")
    question: str
    mode: Mode
    inputs: dict[str, object]
    input_url_refs: tuple[str, ...] = ()
    sources: dict[str, str]
    check: tuple[str, ...]
    gold: tuple[Gold, ...] = ()

    def query(self) -> CarQuery:
        data = dict(self.inputs)
        if self.input_url_refs:
            data["urls"] = [self.sources[key] for key in self.input_url_refs]
        return CarQuery.model_validate(data)

    @model_validator(mode="after")
    def references(self) -> "Case":
        for ref in (*self.input_url_refs, *(item.probe for item in self.gold)):
            if ref not in self.sources:
                raise ValueError(f"{self.id} references an unknown source {ref}")
        for url in self.sources.values():
            url_key(url)
        self.query()
        return self


class Panel(Spec):
    version: Literal[1]
    read_date_pacific: str
    scope: str
    check_definitions: dict[str, str]
    questions: tuple[Case, ...]

    @model_validator(mode="after")
    def check_ids(self) -> "Panel":
        ids = {case.id for case in self.questions}
        if len(ids) != len(self.questions) or not ids:
            raise ValueError("Expected a nonempty panel with unique case IDs")
        for case in self.questions:
            if unknown := set(case.check) - self.check_definitions.keys():
                raise ValueError(f"{case.id} references undefined checks {sorted(unknown)}")
        return self


class Probe(Spec):
    id: str
    requested: str
    landed: str
    at: datetime
    status: str
    usability: str
    http_status: int | None = None

    @property
    def provider(self) -> str:
        return source_key(self.id)


def load_panel(path: Path) -> Panel:
    with path.open(encoding="utf-8") as stream:
        return Panel.model_validate(yaml.safe_load(stream))


def load_probes(path: Path) -> dict[str, Probe]:
    with path.open(encoding="utf-8", newline="") as stream:
        rows = tuple(csv.DictReader(stream, delimiter="\t"))
    result = {
        row["id"]: Probe(
            id=row["id"],
            requested=row["requested_url"],
            landed=row["landed_url"],
            at=datetime.fromisoformat(row["fetched_at_utc"]),
            status=row["hearth_status"],
            usability=row["usability"],
            http_status=int(row["http_status"]) if row["http_status"].isdigit() else None,
        )
        for row in rows
    }
    if len(result) != len(rows) or not result:
        raise ValueError("Expected a nonempty ledger with unique probe IDs")
    return result


def check_addresses(panel: Panel, probes: dict[str, Probe]) -> None:
    for case in panel.questions:
        for name, address in case.sources.items():
            probe = probes.get(name)
            if probe is None or url_key(address) not in {
                url_key(probe.requested),
                url_key(probe.landed),
            }:
                raise ValueError(f"{case.id} source {name} does not match the probe ledger")
