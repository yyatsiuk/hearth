"""Independently authored synthetic inputs in the public source's document shape."""

import json
import re
from pathlib import Path

from panel import Probe

from hearth.cars.contracts import ReadTarget
from hearth.models import ContentType, Document, Status

_LINK = re.compile(r"\]\((https://[^()\s]+)\)")
# Reconstruct these failure shapes solely for offline coverage checks.
_REFUSAL_FIXTURES = frozenset({"edmunds", "statvin"})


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
