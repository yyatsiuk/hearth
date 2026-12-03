"""A manufacturer bulletin from NHTSA's public model-year vehicle details."""

import re
from collections.abc import Iterable

from pydantic import Field, StrictInt

from hearth.models import Document
from hearth.offers.cars.contracts import Batch, CarQuery, Claim, ReadTarget, Row
from hearth.offers.cars.official.common import RecordSource, batch, ref, row, single_year
from hearth.offers.cars.privacy import has_contact
from hearth.offers.cars.problems.sources import Payload

_PREFIX = "https://api.nhtsa.gov/vehicles/"
_QUERY = "/details?data=manufacturercommunications&productDetail=minimal&name="
_LINK = "https://api.nhtsa.gov/safetyIssues/byNhtsaId?nhtsaId={}&filter=issueType&filterValue=manufacturerCommunications"
_BULLETIN = re.compile(r"\b(?:T[- ]?SB|technical (?:service )?bulletin|service bulletin)\b", re.I)
_DTC = re.compile(r"\b[BCPU][0-3][0-9A-F]{3}\b")
_INACTIVE = re.compile(
    r"\b(?:this bulletin is (?:now )?obsolete|obsolete (?:notice|bulletin)|has been superseded)\b",
    re.I,
)


class BulletinQuery(CarQuery):
    vehicle_id: int = Field(gt=0)
    component: str


class Issues(Payload):
    manufacturerCommunications: tuple[dict[str, object], ...]


class Vehicle(Payload):
    vehicleId: StrictInt
    make: str
    vehicleModel: str
    modelYear: StrictInt
    safetyIssues: Issues


class Response(Payload):
    meta: dict[str, object]
    results: tuple[Vehicle, ...]


def _targets(q: CarQuery) -> Iterable[str]:
    if isinstance(q, BulletinQuery):
        yield f"{_PREFIX}{q.vehicle_id}{_QUERY}"


def excerpt(summary: str) -> str:
    text = " ".join(summary.split())
    # Revision notices can open with a long list of printing/equipment changes before the symptom.
    if "revision notice" in text[:75].casefold() and (
        start := re.search(r"\bSome (?:19|20)\d{2}\b", text)
    ):
        text = text[start.start() :]
    if len(text) <= 420:
        return text
    last_sentence = text.rfind(". ", 200, 420)
    return text[: last_sentence + 1] if last_sentence > 0 else text[:419].rsplit(" ", 1)[0] + "…"


def _words(text: str) -> set[str]:
    return {w.removesuffix("s") for w in re.findall(r"[a-z]+", text.casefold())}


def _candidate(
    entry: dict[str, object], words: set[str], target: ReadTarget, doc: Document
) -> tuple[tuple[bool, bool, int], Row] | None:
    code, ident, summary = (
        entry.get(k) for k in ("manufacturerCommunicationNumber", "nhtsaIdNumber", "summary")
    )
    if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ./_\-]{0,45}", code):
        return None
    if type(ident) not in {str, int} or not re.fullmatch(r"[0-9]{8}", str(ident)):
        return None
    if (
        not isinstance(summary, str)
        or not summary
        or has_contact(summary)
        or _INACTIVE.search(summary)
        or not _BULLETIN.search(f"{code} {summary}")
    ):
        return None
    reference = ref(target, doc, f"NHTSA {ident}")
    link = _LINK.format(ident)
    url = link if entry.get("associatedDocuments") == link else target.url
    claim = Claim(
        field="service_bulletin",
        qualifier=code,
        value=" ".join(summary.split()),
        unit=None,
        refs=(reference,),
    )
    # Prefer the year's leading complaint component, then a diagnostic code, then a newer ID.
    rank = (bool(_words(summary) & words), bool(_DTC.search(summary)), int(str(ident)))
    link_claim = Claim(field="bulletin_url", value=url, unit=None, refs=(reference,))
    return rank, row(reference, str(ident), (claim, link_claim))


def _read(q: CarQuery, target: ReadTarget, doc: Document) -> Batch:
    if not isinstance(q, BulletinQuery) or target.url not in _targets(q):
        raise ValueError("unbound vehicle configuration")
    data = Response.model_validate_json(doc.markdown)
    (vehicle,) = data.results
    if data.meta.get("status") != 200 or (
        vehicle.vehicleId,
        vehicle.modelYear,
        vehicle.make.casefold(),
        vehicle.vehicleModel.casefold(),
    ) != (q.vehicle_id, single_year(q), (q.make or "").casefold(), (q.model or "").casefold()):
        raise ValueError("different model-year configuration")
    words = _words(q.component) - {"service", "system", "and", "other", "or", "unknown"}
    candidates = [
        candidate
        for entry in vehicle.safetyIssues.manufacturerCommunications
        if (candidate := _candidate(entry, words, target, doc))
    ]
    if not candidates:
        return batch(
            target,
            doc,
            status="empty",
            reason="No identified technical service bulletin on this read.",
        )
    ordered = sorted(candidates, key=lambda pair: pair[0], reverse=True)
    distinct: dict[int, Row] = {}
    for rank, record in ordered:
        distinct.setdefault(rank[2], record)
    return batch(target, doc, distinct.values(), total=len(distinct))


BULLETINS = RecordSource(
    "nhtsa_bulletins",
    lambda url: bool(
        re.fullmatch(re.escape(_PREFIX) + r"[1-9][0-9]{0,9}" + re.escape(_QUERY), url)
    ),
    _targets,
    _read,
)
