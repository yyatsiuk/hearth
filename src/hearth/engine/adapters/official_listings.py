"""Selected rows from the publisher's filtered list; each row keeps its identifiers and dates."""

from __future__ import annotations

import json
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from lxml import etree, html

from hearth.engine.adapters.official_data import obj, recall_flags
from hearth.engine.adapters.official_text import Summary, excerpt
from hearth.engine.adapters.official_urls import Record, target, vehicle_record


def studies(record: Record, body: bytes) -> Summary:
    data = obj(body)
    rows = data["studies"]
    if not isinstance(rows, list):
        raise ValueError("Missing ClinicalTrials.gov study list")
    fields = []
    # Cap the summary, not the query. Keep the service's ranking and requested page boundary.
    for row in rows[:10]:
        p = row["protocolSection"]
        ident, status = p["identificationModule"], p["statusModule"]
        nct = ident["nctId"]
        if not re.fullmatch(r"NCT\d{8}", nct):
            raise ValueError("Invalid study ID")
        condition = ", ".join(p.get("conditionsModule", {}).get("conditions", []))
        drugs = ", ".join(
            i["name"] for i in p.get("armsInterventionsModule", {}).get("interventions", [])
        )
        field = (
            f"[{nct}](https://clinicaltrials.gov/study/{nct}) · {ident['briefTitle']}\n"
            f"{status['overallStatus']}"
        )
        if posted := status.get("lastUpdatePostDateStruct"):
            field += " · last update posted " + posted["date"]
        if condition:
            field += "\nConditions: " + excerpt(condition, 120)
        if drugs:
            field += "\nInterventions: " + excerpt(drugs, 140)
        fields.append(field)
    parts = urlsplit(record.endpoint)
    controls = dict(parse_qsl(parts.query))
    total = f" · {data['totalCount']} matches" if "totalCount" in data else ""
    info = f"ClinicalTrials.gov · {len(rows)} studies on this page{total}."
    if len(rows) > 10:
        info += " First ten summarized. Read the source in full mode for the entire page."
    # Keep a continuation outside the section budget so it survives long result lists.
    if token := data.get("nextPageToken"):
        controls["pageToken"] = token
        next_url = urlunsplit(parts._replace(query=urlencode(controls)))
        info += f" [Next results]({next_url})"
    return Summary(
        "ClinicalTrials.gov study search", (info, *fields), ("Status and update by study",)
    )


def category_recall(body: bytes) -> Record:
    # Category pages can embed the complete current recall. Only a single, unpaged
    # article identifies one unambiguous record; a category with several stays a list.
    try:
        tree = html.fromstring(body)
    except etree.ParserError as exc:
        raise ValueError("Invalid CPSC category page") from exc
    urls = tree.xpath('//article[@id="recall-product-node"]//h2/a/@href')
    if len(urls) != 1 or tree.xpath('//a[@rel="next"] | //nav[contains(@class, "pager")]'):
        raise ValueError("Category is not a single recall")
    if not re.fullmatch(r"/Recalls/\d{4}/[\w%-]{1,420}", urls[0], re.I):
        raise ValueError("Missing CPSC recall link")
    record = target("https://www.cpsc.gov" + urls[0])
    if record is None or record.kind != "product":
        raise ValueError("Unknown CPSC record")
    return record


def campaign(record: Record, body: bytes) -> Summary:
    data = obj(body)
    rows = data["results"]
    if (
        not rows
        or len(rows) != data["Count"]
        or any(r["NHTSACampaignNumber"] != record.key for r in rows)
    ):
        raise ValueError("No matching recall campaign")
    fields = []
    for row in rows:
        flags = recall_flags(row)
        fields.append(
            f"{row['ModelYear']} {row['Make']} {row['Model']} · {row['Component']} · "
            f"received (DD/MM/YYYY) {row['ReportReceivedDate']}" + (f" · {flags}" if flags else "")
        )
    first = rows[0]
    # Vehicle rows can carry distinct recall descriptions; do not apply the first to all.
    if any(any(row[k] != first[k] for k in ("Summary", "Consequence", "Remedy")) for row in rows):
        raise ValueError("Campaign contains multiple distinct notices")
    return Summary(
        f"NHTSA campaign {record.key}",
        (
            first["Summary"],
            "Consequence: " + first["Consequence"],
            "Remedy: " + first["Remedy"],
            *fields,
        ),
        ("Affected vehicles",),
    )


def products(record: Record, body: bytes) -> Summary:
    rows = json.loads(body)
    if not isinstance(rows, list):
        raise ValueError("Missing CPSC recall list")
    fields = [
        f"CPSC product search: {record.key} · {len(rows)} recalls returned. Latest dates first."
    ]
    for row in sorted(rows, key=lambda r: r["RecallDate"], reverse=True)[:10]:
        notice = target(row["URL"])
        if not notice or notice.kind != "product":
            raise ValueError("Unknown CPSC recall URL")
        hazards = "; ".join(h["Name"] for h in row["Hazards"])
        remedies = ", ".join(r["Option"] for r in row["RemedyOptions"])
        fields.append(
            f"[{row['RecallNumber']}]({row['URL']}) · {row['RecallDate'][:10]} · {row['Title']}\n"
            f"Hazard: {excerpt(hazards, 220)} · Remedy: {remedies}"
        )
    return Summary("CPSC product recalls", tuple(fields), ("Recall notices",))


def vehicle_search(record: Record, body: bytes) -> Record:
    year, vehicle = record.key.split(" ", 1)
    # The form supplies one string. Only the publisher knows whether words belong
    # to the make or the model (for example, LAND ROVER / RANGE ROVER SPORT).
    names = {r["make"].upper() for r in obj(body)["results"] if str(r["modelYear"]) == year}
    matches = [name for name in names if vehicle.startswith(name + " ")]
    if len(matches) != 1:
        raise ValueError("No unambiguous make in the requested model year")
    make = matches[0]
    result = vehicle_record(year, make, vehicle[len(make) + 1 :])
    if result is None:
        raise ValueError("Invalid NHTSA model")
    return result
