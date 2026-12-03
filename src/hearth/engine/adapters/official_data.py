"""Fields from the public JSON contracts, with scope and record identity checked before use."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from urllib.parse import urlsplit

from hearth.engine.adapters.official_text import FIELD_CHARS, Summary, excerpt, flat
from hearth.engine.adapters.official_urls import Record, target
from hearth.engine.adapters.trial_outcomes import outcome_fields
from hearth.request_context import original_redirect
from hearth.text.text_cut import sentence_cut


def obj(body: bytes) -> dict[str, Any]:
    value = json.loads(body)
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON record")
    return value


def trial(record: Record, body: bytes) -> Summary:
    source = obj(body)
    p = source["protocolSection"]
    ident, status, design = p["identificationModule"], p["statusModule"], p["designModule"]
    if ident["nctId"] != record.key:
        raise ValueError("Mismatched study")
    posted = status["lastUpdatePostDateStruct"]["date"]
    verified = status.get("statusVerifiedDate", "date unavailable")
    processed = source["derivedSection"]["miscInfoModule"]["versionHolder"]
    state = status["overallStatus"]
    fields = [
        f"ClinicalTrials.gov study {record.key} · {state.replace('_', ' ').capitalize()} "
        f"({state}, verified {verified}) · last update posted {posted} · processed {processed}",
    ]
    for name, key in (
        ("Start", "startDateStruct"),
        ("Primary completion", "primaryCompletionDateStruct"),
        ("Study completion", "completionDateStruct"),
    ):
        if when := status.get(key):
            fields.append(f"{name}: {when['date']} {when.get('type', '')}")
    fields.append("Lead sponsor: " + p["sponsorCollaboratorsModule"]["leadSponsor"]["name"])
    fields.append("Study design: " + " · ".join([design["studyType"], *design.get("phases", [])]))
    if n := design.get("enrollmentInfo"):
        fields.append(f"Enrollment: {n['count']} {n.get('type', '')}")
    if isinstance(source.get("hasResults"), bool):
        fields.append("Study results posted: " + ("yes" if source["hasResults"] else "no"))
    note = (
        "Selected registry fields. Long descriptions shortened. Check the study record for updates."
    )
    room = FIELD_CHARS - sum(len(field) + 2 for field in (*fields, note))
    results = source.get("resultsSection", {}).get("outcomeMeasuresModule", {})
    outcomes = outcome_fields(p.get("outcomesModule", {}), results, room)
    fields.extend(outcomes)
    if abstract := p.get("descriptionModule", {}).get("briefSummary"):
        room -= sum(len(field) + 2 for field in outcomes)
        if summary := sentence_cut(excerpt(abstract, 900), max(0, room - 2)):
            fields.append(summary)
    fields.append(note)
    return Summary(ident["briefTitle"], tuple(fields), tuple(k.removesuffix("Module") for k in p))


# render() keeps 4,950 characters of fields; the separators between them count here too.
_VEHICLE_CHARS = 4_950
_FLAGS = (
    ("parkIt", "Park it"),
    ("parkOutSide", "Park outside"),
    ("overTheAirUpdate", "Over-the-air update"),
)


def recall_flags(row: dict[str, Any]) -> str:
    """NHTSA's yes/no advice per campaign, such as park outside; never cut for size."""
    return " · ".join(
        f"{label}: {'yes' if row[key] else 'no'}"
        for key, label in _FLAGS
        if isinstance(row.get(key), bool)
    )


def vehicle(record: Record, body: bytes) -> Summary:
    data = obj(body)
    campaigns = data["results"]
    count = data["Count"]
    # The ordinary ladder can try the vehicle page; the original-public recall read
    # has only this endpoint, whose explicit, validated zero is already an answer.
    if (
        not isinstance(campaigns, list)
        or type(count) is not int
        or len(campaigns) != count
        or (not campaigns and original_redirect.get() is None)
    ):
        raise ValueError("No complete vehicle recall list")
    ordered = sorted(
        campaigns,
        key=lambda c: datetime.strptime(c["ReportReceivedDate"], "%d/%m/%Y"),
        reverse=True,
    )
    if any(
        " ".join([c["ModelYear"], c["Make"], c["Model"]]).upper() != record.key for c in ordered
    ):
        raise ValueError("Vehicle does not match")
    intro = f"NHTSA lists {len(campaigns)} model-year campaigns. Unrepaired status requires a VIN."
    ids = tuple(c["NHTSACampaignNumber"] for c in ordered)
    if original_redirect.get() is not None:
        fields = tuple(
            f"{_campaign_head(c)}\nSummary: {recall_sentence(c['Summary'])}" for c in ordered
        )
        return Summary(record.key + " recalls", (intro, *fields), ids)
    sections, brief = _campaigns(ordered, len(intro), 0)
    if brief:
        # Read again leaving room for the note at its longest, naming every campaign.
        sections, brief = _campaigns(ordered, len(intro), len(_cut_note(ids)) + 2)
    note = (_cut_note(brief),) if brief else ()
    return Summary(record.key + " recalls", (intro, *sections, *note), ids)


def recall_sentence(value: str) -> str:
    text = flat(value)
    ends = list(re.finditer(r"(?<!\bInc)(?<!\bCo)(?<!\bLtd)(?<!\bU\.S)[.!?](?=\s+[A-Z])", text))
    if not ends:
        return text
    first = text[: ends[0].end()]
    if re.search(r"\bis recalling (?:certain|some)\b", first, re.I):
        second_end = ends[1].end() if len(ends) > 1 else len(text)
        return text[ends[0].end() : second_end].strip()
    return first


def _campaigns(
    ordered: list[dict[str, Any]], used: int, reserve: int
) -> tuple[list[str], list[str]]:
    """Every campaign keeps its heading and flags; text goes to those that still fit."""
    heads = [_campaign_head(c) for c in ordered]
    sections: list[str] = []
    brief: list[str] = []
    for i, (c, head) in enumerate(zip(ordered, heads, strict=True)):
        full = (
            f"{head}\n{sentence_cut(flat(c['Summary']), 210)}\n"
            f"Consequence: {sentence_cut(flat(c['Consequence']), 160)}\n"
            f"Remedy: {sentence_cut(flat(c['Remedy']), 235)}"
        )
        later = sum(len(h) + 2 for h in heads[i + 1 :])
        if used + len(full) + 2 + later + reserve <= _VEHICLE_CHARS:
            sections.append(full)
        else:
            sections.append(head)
            brief.append(c["NHTSACampaignNumber"])
        used += len(sections[-1]) + 2
    return sections, brief


def _cut_note(brief: Sequence[str]) -> str:
    return (
        f"Summary, consequence and remedy not shown for size: {', '.join(brief)}. "
        "Read one at its campaign address, such as "
        f"https://api.nhtsa.gov/recalls/campaignNumber?campaignNumber={brief[0]}, "
        "or name the fields in a query (for example Remedy parkOutSide) to get them "
        "for every campaign."
    )


def _campaign_head(c: dict[str, Any]) -> str:
    flags = recall_flags(c)
    return (
        f"## {c['NHTSACampaignNumber']} · {c['Component']}\n"
        f"Received (DD/MM/YYYY): {c['ReportReceivedDate']}" + (f" · {flags}" if flags else "")
    )


def product(record: Record, body: bytes) -> Summary:
    rows = json.loads(body)
    if not isinstance(rows, list):
        raise ValueError("Invalid recall records")
    if record.kind == "product_number":
        rows = [r for r in rows if r["RecallNumber"] == record.key]
        if len(rows) != 1:
            raise ValueError("No unique CPSC recall number")
        row = rows[0]
    else:
        row = next(
            (
                r
                for r in rows
                if r["URL"].rstrip("/").casefold() == record.key.rstrip("/").casefold()
            ),
            None,
        )
    if not row:
        raise ValueError("No exact CPSC recall URL")
    fields = [
        f"CPSC recall {row['RecallNumber']} · recall date {row['RecallDate'][:10]} "
        f"· last published {row['LastPublishDate'][:10]}"
    ]
    options = ", ".join(
        item["Option"] for item in row.get("RemedyOptions", []) if item.get("Option")
    )
    if description := row.get("Description"):
        fields.append(excerpt(description, 800))
    for group in ("Products", "Hazards", "Injuries", "Remedies"):
        for item in row[group][:4]:
            fields.append(f"{group}: {excerpt(item['Name'], 680)}")
            if units := item.get("NumberOfUnits"):
                fields.append(
                    "Units: " + excerpt(units, 150) + (f" · Remedy: {options}" if options else "")
                )
    return Summary(
        row["Title"], tuple(fields), tuple(k for k, v in row.items() if v and isinstance(v, list))
    )


def forecast(record: Record, body: bytes) -> Summary:
    p = obj(body)["properties"]
    periods = p["periods"]
    if not periods:
        raise ValueError("No forecast periods")
    if record.kind == "zone":
        if p["zone"] != record.endpoint.removesuffix("/forecast"):
            raise ValueError("Forecast zone differs from the requested zone")
        return Summary(
            f"NWS zone forecast · {record.key}",
            (
                f"National Weather Service · forecast updated {p['updated']}",
                *(f"**{v['name']}**: {excerpt(v['detailedForecast'], 450)}" for v in periods[:14]),
            ),
            tuple(v["name"] for v in periods[:14]),
        )
    place = "grid" if record.kind == "grid" else "point"
    fields = [
        f"National Weather Service · {place} {record.key} · forecast issued {p['updateTime']}"
    ]
    for period in periods[:14]:
        fields.append(
            f"**{period['name']}** ({period['startTime']}): "
            f"{excerpt(period['detailedForecast'], 450)}"
        )
    return Summary("NWS point forecast", tuple(fields), tuple(t["name"] for t in periods[:14]))


def alerts(record: Record, body: bytes) -> Summary:
    data = obj(body)
    events = data["features"]
    # The native area feed itself reports zero active alerts with an update time.
    # An event selected on the ordinary website can still have its own page text.
    if not events and not record.endpoint.startswith("https://api.weather.gov/alerts/active?area="):
        raise ValueError("No active alerts")
    fields = [
        f"National Weather Service · {record.key} · feed updated {data['updated']} "
        f"· {len(events)} alerts"
    ]
    for item in events[:8]:
        p = item["properties"]
        alert = (
            f"## {p['event']}\n{excerpt(p['headline'], 250)}\n"
            f"{excerpt(p['areaDesc'], 140)} · sent {p['sent']} · expires {p['expires']}\n"
            f"Alert ID: {p['id']}"
        )
        for key in ("description", "instruction"):
            if p.get(key):
                alert += f"\n{key.capitalize()}: {excerpt(p[key], 320)}"
        fields.append(alert)
    return Summary(
        "NWS active alerts for " + record.key,
        tuple(fields),
        tuple(dict.fromkeys(i["properties"]["event"] for i in events)) or ("Active alert count",),
    )


def _cpi_changes(rows: list[dict[str, Any]]) -> list[str]:
    monthly = [r for r in rows if r["period"] in {f"M{i:02d}" for i in range(1, 13)}]
    by_month = {(int(r["year"]), r["period"]): r["value"] for r in monthly}
    fields = []
    for row in monthly:
        date = f"{row['periodName']} {row['year']}"
        prior = by_month.get((int(row["year"]) - 1, row["period"]))
        current = row["value"]
        if prior and prior != "-" and current != "-" and Decimal(prior) > 0:
            change = 100 * (Decimal(current) / Decimal(prior) - 1)
            fields.append(f"{date} 12-month change: {change:.1f}% (calculated from index levels).")
            break
        if not fields:
            fields.append(f"{date} 12-month change unavailable from the published index levels.")
    return fields


def bls(record: Record, body: bytes) -> Summary:
    data = obj(body)
    if data.get("status") != "REQUEST_SUCCEEDED":
        raise ValueError("BLS did not return the series")
    series = data["Results"]["series"][0]
    if series["seriesID"] != record.key or not series["data"]:
        raise ValueError("No matching BLS observations")
    fields = [f"Bureau of Labor Statistics series {record.key}"]
    if record.key == "CUUR0000SA0":
        fields.append("CPI-U, all items, U.S. city average (index, not seasonally adjusted).")
        fields.extend(_cpi_changes(series["data"]))
    elif record.key == "LNS14000000":
        fields.append("U.S. unemployment rate (percent, seasonally adjusted).")
    for row in series["data"][:40]:
        notes = " ".join(f.get("text", "") for f in row.get("footnotes", []))
        period = f"{row['year']} {row['periodName']} ({row['period']})"
        fields.append(f"{period}: **{row['value']}** {notes}".rstrip())
    return Summary(
        "BLS series " + record.key,
        tuple(fields),
        tuple(dict.fromkeys(r["year"] for r in series["data"])),
    )


def register_date(record: Record, data: dict[str, Any], url: str) -> str:
    if data.get("document_number") != record.key:
        raise ValueError("Mismatched Federal Register document")
    published = data.get("publication_date")
    if not isinstance(published, str) or date.fromisoformat(published).isoformat() != published:
        raise ValueError("Invalid Federal Register publication date")
    page = data.get("html_url")
    if not isinstance(page, str):
        raise ValueError("Missing Federal Register publication address")
    match = target(page)
    if match is None or match.kind != "register" or match.key != record.key:
        raise ValueError("Mismatched Federal Register publication address")
    parts = published.split("-")
    if urlsplit(page).path.split("/")[2:5] != parts:
        raise ValueError("Invalid Federal Register publication date")
    path = urlsplit(url).path
    if path.startswith("/documents/") and path.split("/")[2:5] != parts:
        raise ValueError("Federal Register issue date does not match the page")
    return published


def _register_identifiers(d: dict[str, Any]) -> list[str]:
    def values(key: str) -> str:
        items = d.get(key)
        return (
            ", ".join(
                dict.fromkeys(
                    flat(item) for item in items if isinstance(item, str) and item.strip()
                )
            )
            if isinstance(items, list)
            else ""
        )

    identifiers = [
        f"{label}: {value}"
        for key, label in (("docket_ids", "Docket identifiers"), ("regulation_id_numbers", "RIN"))
        if (value := values(key))
    ]
    cfr = []
    if isinstance(refs := d.get("cfr_references"), list):
        for ref in refs:
            if not isinstance(ref, dict) or not isinstance(ref.get("title"), int):
                continue
            citation = f"{ref['title']} CFR"
            for key in ("chapter", "part"):
                part = ref.get(key)
                if isinstance(part, (str, int)) and str(part).strip():
                    citation += f" {key} {flat(str(part))}"
            cfr.append(citation)
    return ([" · ".join(identifiers)] if identifiers else []) + (
        ["CFR references: " + ", ".join(dict.fromkeys(cfr))] if cfr else []
    )


def register(record: Record, body: bytes, url: str = "") -> Summary:
    d = obj(body)
    published = register_date(record, d, url)
    agencies = ", ".join(flat(a["name"]) for a in d["agencies"] if a.get("name"))
    citation = excerpt(d["citation"], 120)
    fields = [
        f"Federal Register document {record.key} · published {published} · {citation}",
        f"{excerpt(d['type'], 80)} · {excerpt(agencies, 240)}",
        *_register_identifiers(d),
        f"Pages {d['start_page']}-{d['end_page']}",
    ]
    for field in ("action", "dates", "effective_on", "comments_close_on", "abstract"):
        if d.get(field):
            fields.append(field.replace("_", " ").capitalize() + ": " + excerpt(d[field], 1400))
    if d.get("pdf_url"):
        fields.append(f"[Official published PDF]({d['pdf_url']})")
    return Summary(
        d["title"],
        tuple(fields),
        tuple(
            k
            for k in (
                "dates",
                "abstract",
                "cfr_references",
                "docket_ids",
                "regulation_id_numbers",
                "full_text_xml_url",
            )
            if d.get(k)
        ),
    )
