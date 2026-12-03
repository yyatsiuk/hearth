"""Exact public NHTSA models, campaign flags and agreement across configurations."""

import re
from collections.abc import Iterable
from urllib.parse import urlencode

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr

from hearth.models import Document
from hearth.offers.cars.contracts import Batch, CarQuery, ReadTarget
from hearth.offers.cars.official.common import (
    RecordSource,
    batch,
    claim,
    parameters,
    ref,
    row,
    single_year,
)
from hearth.offers.cars.official.nhtsa import NHTSA
from hearth.offers.cars.problems.complaints import complaint_urls, summarize

_SEARCH = "https://api.nhtsa.gov/vehicles/bySearch?"
_RECALL = "https://api.nhtsa.gov/recalls/recallsByVehicle?"


class Payload(BaseModel):
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)


class Campaign(Payload):
    Make: StrictStr
    Model: StrictStr
    ModelYear: StrictStr
    NHTSACampaignNumber: StrictStr = Field(pattern=r"^[0-9]{2}[A-Z][0-9]{6}$")
    Component: StrictStr = Field(pattern=r"^[A-Za-z0-9 ,:/&()'\-]{1,250}$")
    parkIt: StrictBool | None = None
    parkOutSide: StrictBool | None = None


class CampaignList(Payload):
    Count: StrictInt = Field(ge=0)
    results: tuple[Campaign, ...]


def _recall_urls(q: CarQuery) -> Iterable[str]:
    # The ordinary adapter renders a short campaign list; JSON includes every urgency flag.
    for target in NHTSA.targets(q.model_copy(update={"topic": "recalls"})):
        yield target.url + "&format=json"


def _recall_url(url: str) -> bool:
    return (
        url.startswith(_RECALL)
        and url.endswith("&format=json")
        and NHTSA.matches(url.removesuffix("&format=json"))
    )


def _campaigns(q: CarQuery, t: ReadTarget, doc: Document) -> Batch:
    if t.url not in _recall_urls(q):
        raise ValueError("campaign selector changed")
    data = CampaignList.model_validate_json(doc.markdown)
    if data.Count != len(data.results):
        raise ValueError("incomplete campaign list")
    by_id: dict[str, list[Campaign]] = {}
    for r in data.results:
        if (r.Make.casefold(), r.Model.casefold(), r.ModelYear) != (
            (q.make or "").casefold(),
            (q.model or "").casefold(),
            str(single_year(q)),
        ):
            raise ValueError("campaign identity mismatch")
        by_id.setdefault(r.NHTSACampaignNumber, []).append(r)
    source = ref(t, doc, "results[] · distinct NHTSACampaignNumber, Component, parkIt, parkOutSide")
    values = [claim(source, "campaigns", len(by_id), "count")]
    flags: dict[str, list[bool | None]] = {"do_not_drive": [], "park_outside": [], "urgent": []}
    for number, entries in by_id.items():
        for component in sorted({r.Component for r in entries}):
            values.append(claim(source, "campaign_component", component, qualifier=number))
        drive = _flag({r.parkIt for r in entries})
        outside = _flag({r.parkOutSide for r in entries})
        flags["do_not_drive"].append(drive)
        flags["park_outside"].append(outside)
        flags["urgent"].append(
            True
            if True in (drive, outside)
            else False
            if drive is False and outside is False
            else None
        )
    for field, states in flags.items():
        if None not in states:
            values.append(claim(source, field, states.count(True), "count"))
    return batch(t, doc, (row(source, t.url, values),), total=len(by_id))


def _flag(values: set[bool | None]) -> bool | None:
    return values.pop() if len(values) == 1 else None


class Configuration(Payload):
    modelYear: StrictInt
    make: StrictStr
    vehicleModel: StrictStr
    vehicleId: StrictInt | None = None
    artemisId: StrictInt | None = None
    complaintsCount: StrictInt | None = Field(None, ge=0)
    recallsCount: StrictInt | None = Field(None, ge=0)
    investigationsCount: StrictInt | None = Field(None, ge=0)
    manufacturerCommunicationsCount: StrictInt | None = Field(None, ge=0)


class Pagination(Payload):
    count: StrictInt
    total: StrictInt
    offset: StrictInt
    nextUrl: StrictStr | None


class Meta(Payload):
    status: StrictInt
    pagination: Pagination


class Search(Payload):
    meta: Meta
    results: tuple[Configuration, ...]


def _overview_urls(q: CarQuery) -> Iterable[str]:
    query = f"{single_year(q)} {q.make} {q.model}"
    yield _SEARCH + urlencode({"offset": 0, "max": 100, "query": query})


def _overview_url(url: str) -> bool:
    if not url.startswith(_SEARCH):
        return False
    p = parameters(url)
    return (
        p.keys() == {"offset", "max", "query"}
        and p["offset"] == "0"
        and p["max"] == "100"
        and bool(re.fullmatch(r"[0-9]{4} [A-Za-z0-9 .+\-]{3,101}", p["query"]))
    )


def _overview(q: CarQuery, t: ReadTarget, doc: Document) -> Batch:
    if t.url not in _overview_urls(q):
        raise ValueError("overview selector changed")
    data = Search.model_validate_json(doc.markdown)
    page = data.meta.pagination
    if (
        data.meta.status != 200
        or page.offset
        or page.nextUrl
        or not len(data.results) == page.count == page.total
    ):
        raise ValueError("incomplete configurations")
    candidates = [
        r
        for r in data.results
        if r.modelYear == single_year(q) and r.make.casefold() == (q.make or "").casefold()
    ]
    name = (q.model or "").upper()
    matches = [r for r in candidates if r.vehicleModel.upper() == name]
    alias = None
    if not matches:
        trims = [r for r in candidates if r.vehicleModel.upper().startswith(name + " ")]
        products = {r.artemisId for r in trims}
        # A trim badge can be a publisher lookup key for one shared ODI product (Arteon SE).
        # A prefix alone could mix EVs, different bodies, or unrelated generations.
        if (
            trims
            and len(products) == 1
            and all(
                r.artemisId
                and re.fullmatch(
                    r"(?:S|SE|SEL|LE|XLE|LX|EX|SL|SV|LT|LTZ)(?: [A-Z0-9-]+)*",
                    r.vehicleModel.upper().removeprefix(name + " "),
                )
                for r in trims
            )
        ):
            matches = trims
            alias = min((r.vehicleModel for r in trims), key=lambda m: (len(m), m))
    if not matches:
        return batch(t, doc, status="empty", reason="No exact NHTSA make/model/year match.")
    source = ref(t, doc, "bySearch · all exact make, vehicleModel and modelYear configurations")
    claims = [claim(source, "model_year_verified", 1)]
    for field, counts in (
        ("overview_complaints", {r.complaintsCount for r in matches}),
        ("overview_recalls", {r.recallsCount for r in matches}),
        ("investigations", {r.investigationsCount for r in matches}),
        ("communications", {r.manufacturerCommunicationsCount for r in matches}),
    ):
        if len(counts) == 1 and (value := counts.pop()) is not None:
            claims.append(claim(source, field, value, "count"))
    reason = "" if len(claims) == 5 else "Configurations disagree or omit a count."
    ids = {r.vehicleId for r in matches}
    if not alias and len(ids) == 1 and (vehicle_id := ids.pop()):
        claims.append(claim(source, "vehicle_id", vehicle_id))
    if alias:
        claims.append(claim(source, "lookup_model", alias))
        claims.extend(
            claim(source, "product_model", model)
            for model in sorted({r.vehicleModel for r in matches})
        )
        claims.append(claim(source, "artemis_id", matches[0].artemisId or 0))
    return batch(
        t, doc, (row(source, t.url, claims),), reason=reason, status="partial" if reason else "ok"
    )


COMPLAINTS = RecordSource("nhtsa", NHTSA.matches, complaint_urls, summarize)
CAMPAIGNS = RecordSource("nhtsa_campaigns", _recall_url, _recall_urls, _campaigns)
OVERVIEW = RecordSource("nhtsa_vehicle", _overview_url, _overview_urls, _overview)
