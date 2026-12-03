"""Use the existing recall adapter and keep model-page counts separate from archive cases."""

import re
from collections.abc import Iterable
from datetime import datetime
from urllib.parse import quote, unquote, urlencode

from hearth.engine.adapters.official_data import recall_sentence
from hearth.engine.adapters.official_urls import NHTSA as RECALL_API
from hearth.engine.adapters.official_urls import vehicle_record
from hearth.models import Document
from hearth.offers.cars.contracts import Batch, CarQuery, ReadTarget, Row
from hearth.offers.cars.official.common import (
    RecordSource,
    batch,
    claim,
    matches_model,
    parameters,
    ref,
    row,
    single_year,
)
from hearth.offers.cars.official.complaints import complaints
from hearth.offers.cars.official.investigations import (
    ARCHIVE_URL,
    CATALOG_URL,
    LAYOUT_URL,
    parse_projection,
)
from hearth.offers.cars.official.overview import model_page, overview
from hearth.offers.cars.official.safety import VEHICLE, VEHICLE_SEGMENT, vehicle_page

_COMPLAINT = "https://api.nhtsa.gov/complaints/complaintsByVehicle?"
_RECALL_PAGE = re.compile(
    rf"https://www\.nhtsa\.gov/vehicle/((?:19|20)\d\d)/({VEHICLE_SEGMENT})/({VEHICLE_SEGMENT})"
    rf"(?:/{VEHICLE_SEGMENT}){{0,2}}#recalls",
    re.ASCII,
)
_HEAD = re.compile(r"^## ([0-9]{2}[A-Z][0-9]{6}) · ([^\n]+)$", re.M)
_CONTACT = re.compile(
    r"(?i)[\w.+-]+@[\w.-]+\.[a-z]{2,}|"
    r"(?<!\d)(?:\+?1[ .-]?)?\(?[2-9]\d{2}\)?[ .-]*\d{3}[ .-]*\d{4}(?!\d)"
)


def _model_params(url: str) -> tuple[str, str, str] | None:
    if url.startswith((_COMPLAINT, RECALL_API)):
        p = parameters(url)
        if p.keys() == {"make", "model", "modelYear"}:
            return p["modelYear"], p["make"], p["model"]
    if m := _RECALL_PAGE.fullmatch(url):
        return m[1], unquote(m[2]), unquote(m[3])
    return None


def _accepts(url: str) -> bool:
    if url in {ARCHIVE_URL, CATALOG_URL, LAYOUT_URL} or VEHICLE.fullmatch(url) or model_page(url):
        return True
    args = _model_params(url)
    return (
        args is not None
        and vehicle_record(*args) is not None
        and ("#" not in url or bool(_RECALL_PAGE.fullmatch(url)))
    )


def _configuration_page(q: CarQuery) -> str | None:
    # The overview route requires both body and drive. Never default a CR-V to AWD.
    parts = re.fullmatch(
        r"(SUV|SEDAN|COUPE|VAN|WAGON|PICKUP)[ /]+(AWD|FWD|RWD|4WD|2WD)", (q.trim or "").upper()
    )
    if not (parts and q.make and q.model and (year := single_year(q))):
        return None
    groups = (str(year), q.make.upper(), q.model.upper(), parts[1], parts[2])
    url = "https://www.nhtsa.gov/vehicle/" + "/".join(quote(v, safe="") for v in groups)
    return url if VEHICLE.fullmatch(url) else None


def _targets(q: CarQuery) -> Iterable[str]:
    year = single_year(q)
    if q.kind != "facts" or q.vin or not (q.make and q.model and year):
        return
    record = vehicle_record(str(year), q.make.lower(), q.model.lower())
    if record is None:
        return
    if q.effective_topic == "recalls":
        yield record.endpoint
    elif q.effective_topic == "complaints":
        yield _COMPLAINT + urlencode(
            {"make": q.make.lower(), "model": q.model.lower(), "modelYear": year}
        )
    elif q.effective_topic in {"safety", "investigations"}:
        if url := _configuration_page(q):
            yield url
        if q.effective_topic == "investigations":
            yield CATALOG_URL
            yield ARCHIVE_URL


def _recalls(t: ReadTarget, doc: Document, scope: tuple[str, str, str]) -> Batch:
    title = " ".join(scope) + " recalls"
    if not any(
        v.casefold() == title.casefold()
        for v in (doc.title or "", *re.findall(r"^# ([^\n]+)", doc.markdown, re.M))
    ):
        raise ValueError("Unmatched adapter record")
    summary = re.search(r"\bNHTSA lists (\d+) model-year campaigns\.", doc.markdown)
    if not summary:
        raise ValueError("Unrecognized adapter response")
    heads = list(_HEAD.finditer(doc.markdown))
    ids = {h[1] for h in heads}
    total = int(summary[1])
    if len(ids) != len(heads) or len(ids) > total:
        raise ValueError("Conflicting campaigns")
    rows: list[Row] = []
    for i, h in enumerate(heads):
        body = doc.markdown[h.end() : heads[i + 1].start() if i + 1 < len(heads) else None]
        when = re.search(r"^Received \(DD/MM/YYYY\): (\d\d/\d\d/\d{4})(?: · |$)", body, re.M)
        remedy = re.search(r"^Remedy: (.+)$", body, re.M)
        date = datetime.strptime(when[1], "%d/%m/%Y").date() if when else None
        r = ref(t, doc, f"{h[1]} · {h[2]}", date)
        fields = [
            claim(r, "campaign_id", h[1]),
            claim(r, "component", h[2]),
            claim(r, "year", int(scope[0])),
            claim(r, "make", scope[1]),
            claim(r, "model", scope[2]),
        ]
        if date:
            fields.append(claim(r, "event_date", date.isoformat()))
        for field, flag in (
            ("do_not_drive", r"(?:Park it|Do not drive)"),
            ("park_outside", "Park outside"),
        ):
            if re.search(
                rf" · {flag}: yes(?= · |$)",
                body.splitlines()[1] if len(body.splitlines()) > 1 else "",
                re.I,
            ):
                fields.append(claim(r, field, "yes"))
        immediate = body.strip().splitlines()
        if len(immediate) > 1 and not immediate[1].startswith(
            ("Remedy:", "Consequence:", "Record outline:")
        ):
            text = recall_sentence(immediate[1].removeprefix("Summary: "))
            if text and not text.startswith("["):
                fields.append(claim(r, "campaign_summary", _CONTACT.sub("[contact omitted]", text)))
        if remedy:
            # The adapter includes manufacturer contacts in the remedy prose.
            fields.append(claim(r, "remedy", _CONTACT.sub("[contact omitted]", remedy[1])))
        rows.append(row(r, "campaign/" + h[1], fields))
    reason = "Model-year campaigns. Repair status for an individual VIN is unknown."
    if len(rows) < total:
        reason += f" The adapter gives details for {len(rows)} of {total} campaigns."
    return batch(
        t, doc, rows, reason=reason, total=total, status="partial" if len(rows) < total else "ok"
    )


def _read(q: CarQuery, t: ReadTarget, doc: Document) -> Batch:
    if q.kind == "history":
        return overview(q, t, doc)
    if q.effective_topic == "investigations":
        if t.url == ARCHIVE_URL:
            return parse_projection(q, t, doc)
        if t.url in {CATALOG_URL, LAYOUT_URL}:
            return batch(
                t,
                doc,
                status="partial",
                reason="Release metadata only. The ZIP supplies individual action records.",
            )
    if VEHICLE.fullmatch(t.url):
        return vehicle_page(q, t, doc)
    scope = _model_params(t.url)
    if scope and matches_model(q, *scope):
        if q.effective_topic == "complaints" and t.url.startswith(_COMPLAINT):
            return complaints(t, doc)
        if q.effective_topic == "recalls" and not t.url.startswith(_COMPLAINT):
            return _recalls(t, doc, scope)
    raise ValueError("Unmatched year/make/model or topic")


NHTSA = RecordSource("nhtsa", _accepts, _targets, _read)
