"""Keep only typed complaint fields before generic page-wall detection sees owner narratives."""

import json

from hearth.models import Document
from hearth.offers.cars.official.complaints import _Response
from hearth.offers.cars.problems.complaints import _symptom
from hearth.offers.cars.source_reads import wall_status


def project_complaints(doc: Document) -> Document:
    if (
        not doc.ok
        or doc.block
        or doc.http_status != 200
        or not doc.markdown.lstrip().startswith("{")
    ):
        return doc
    try:
        payload = json.loads(doc.markdown)
        validated = _Response.model_validate(payload)
    except (ValueError, RecursionError):
        return doc
    # Page-wall matching on the entire JSON would misread an owner's dashboard text.
    # Keep the publisher's own envelope and title authoritative, even on HTTP 200.
    envelope = {k: v for k, v in payload.items() if k != "results"}
    header = doc.model_copy(update={"markdown": json.dumps(envelope, ensure_ascii=False)})
    if wall_status(header):
        return header
    if any(v for k, v in envelope.items() if k.casefold() in {"error", "errors"}):
        return header.model_copy(update={"status": "error", "markdown": ""})
    records = []
    for record, raw in zip(validated.results, payload["results"], strict=True):
        # Rebuild the response using the official typed IDs, components, dates and products.
        # Fixed paraphrases are derived locally. No owner text is carried into wall detection.
        item = record.model_dump()
        for key in ("crash", "fire", "numberOfInjuries", "numberOfDeaths"):
            if key in raw:
                item[key] = raw[key] if type(raw[key]) in {bool, int} else None
        item["symptom"] = _symptom(raw)
        records.append(item)
    return doc.model_copy(
        update={"markdown": json.dumps({"count": validated.count, "results": records})}
    )
