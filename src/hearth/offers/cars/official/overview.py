"""Read the NHTSA model overview once for a history report's counts and crash rating."""

import re
from urllib.parse import quote, unquote

from hearth.models import Document
from hearth.offers.cars.contracts import Batch, CarQuery, ReadTarget, Row
from hearth.offers.cars.official.common import batch, claim, matches_model, ref, row, single_year
from hearth.offers.cars.official.safety import VEHICLE, VEHICLE_SEGMENT, vehicle_page

_MODEL = re.compile(
    rf"https://www\.nhtsa\.gov/vehicle/((?:19|20)\d\d)/({VEHICLE_SEGMENT})/({VEHICLE_SEGMENT})"
)


def overview_url(q: CarQuery, body: str, drive: str) -> str | None:
    if not (q.make and q.model and (year := single_year(q))):
        return None
    parts = [str(year), q.make.upper(), q.model.upper()]
    drive = drive.upper().split("/")[0].strip()
    body = body.upper().split("/")[0].strip()
    if "(SUV)" in body:
        body = "SUV"
    if body in {"SEDAN", "COUPE", "SUV", "VAN", "WAGON", "PICKUP"} and drive in {
        "AWD",
        "4WD",
        "FWD",
        "RWD",
        "2WD",
    }:
        parts.extend((body, drive))
    url = "https://www.nhtsa.gov/vehicle/" + "/".join(quote(p, safe="") for p in parts)
    return url if _MODEL.fullmatch(url) or VEHICLE.fullmatch(url) else None


def model_page(url: str) -> bool:
    return bool(_MODEL.fullmatch(url))


def overview(q: CarQuery, t: ReadTarget, doc: Document) -> Batch:
    m = _MODEL.fullmatch(t.url)
    if VEHICLE.fullmatch(t.url):
        return _configuration(q, t, doc)
    if not m or not matches_model(q, *(unquote(s) for s in m.groups())):
        raise ValueError("Different model")
    subject = " ".join(unquote(s) for s in m.groups())
    # The model-only page can display a default tested configuration. Bind ratings to
    # its exact H1, including the body suffix sometimes glued to the model name.
    headers = re.findall(r"^# (.+)$", doc.markdown.replace(r"\|", "|"), re.M)
    config = (
        re.fullmatch(
            re.escape(subject) + r"\s*([2-5] (?:DR|HB)|SUV|SEDAN|COUPE|PICKUP|VAN|WAGON)"
            r"\s*\|\s*(FWD|RWD|AWD|4WD|2WD)",
            headers[0],
            re.I,
        )
        if len(headers) == 1
        else None
    )
    if config:
        parts = tuple(unquote(s) for s in m.groups())
        return _configuration(q, t, doc, (*parts, *config.groups()))
    titles = headers or [(doc.title or "").split(" | ")[0]]
    if len(titles) != 1 or titles[0].strip().casefold() != subject.casefold():
        raise ValueError("Missing model-year header")
    return _overview_counts(t, doc, [])


def _overview_counts(t: ReadTarget, doc: Document, rows: list[Row]) -> Batch:
    # These publisher badges precede the crash tests; an unlabeled number or a badge
    # repeated with a different value does not establish a population.
    counts = []
    for name in ("Recalls", "Complaints", "Investigations"):
        amounts = set(
            re.findall(rf"(?im)^\s*{name}\s*[:|]?\s*(\d+)\s*$", doc.markdown.replace("**", ""))
        )
        if len(amounts) == 1:
            r = ref(t, doc, f"model overview · {name}")
            field = "investigations_count" if name == "Investigations" else "model_" + name.lower()
            counts.append(claim(r, field, int(amounts.pop()), "count", "model page"))
    if counts:
        rows = [*rows, row(counts[0].refs[0], t.url, counts)]
    if not rows:
        raise ValueError("Missing model counts and ratings")
    return batch(t, doc, rows)


def _configuration(
    q: CarQuery, target: ReadTarget, doc: Document, parts: tuple[str, ...] | None = None
) -> Batch:
    # vehicle_page checks the configured H1 before reading counts. Do not parse badges
    # from a page whose heading did not bind to the selected vehicle.
    sub = q.model_copy(update={"kind": "facts", "topic": "safety", "trim": None})
    rows: list[Row] = []
    for topic in ("safety", "investigations"):
        try:
            part = vehicle_page(
                sub.model_copy(update={"topic": topic}), target, doc, configuration=parts
            )
        except ValueError:
            continue
        rows.extend(part.rows)
    if not rows:
        raise ValueError("Missing configuration counts and ratings")
    return _overview_counts(target, doc, rows)
