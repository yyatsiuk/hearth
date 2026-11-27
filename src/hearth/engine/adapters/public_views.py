"""openFDA labels and recalls, USGS earthquakes and ECB reference rates as compact records.

docs/DESIGN.md section 6, Publisher records for evidence. Each view states the record's own
date first, keeps the publisher's order (newest or highest first) and counts what it
leaves out. Read as plain JSON, these records lost the asked fact: one openFDA label is
about 290 KB with each section cut to a line, USGS times are epoch milliseconds, and the
ECB's rate and its date sit in different parts of the SDMX structure (2026-11-26).
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from hearth.engine.adapters.official_data import obj
from hearth.engine.adapters.official_text import Summary, excerpt, flat
from hearth.engine.adapters.official_urls import Record

# The sections a label question asks about, in label order; the rest are named, not shown.
_SECTIONS = (
    ("boxed_warning", "Boxed warning"),
    ("indications_and_usage", "Indications and usage"),
    ("dosage_and_administration", "Dosage and administration"),
    ("dosage_forms_and_strengths", "Dosage forms and strengths"),
    ("contraindications", "Contraindications"),
    ("warnings_and_cautions", "Warnings and precautions"),
    ("warnings", "Warnings"),
    ("precautions", "Precautions"),
    ("adverse_reactions", "Adverse reactions"),
    ("drug_interactions", "Drug interactions"),
    ("use_in_specific_populations", "Use in specific populations"),
    ("overdosage", "Overdosage"),
)
# The opening of adverse reactions holds the most common ones; the rest is trial tables.
_ADVERSE_CHARS = 1500
# Small enough for an evidence reply to keep the paragraphs a question names (NSAIDs).
_CHUNK = 900
_SUBSECTION = re.compile(r"\s(?=\d{1,2}\.\d{1,2}\s+[A-Z])")


def _chunks(text: str) -> list[str]:
    pieces: list[str] = []
    for part in _SUBSECTION.split(text):
        sentences = re.split(r"(?<=[.;])\s+(?=[A-Z(•])", part)
        current = ""
        for sentence in sentences:
            if current and len(current) + len(sentence) + 1 > _CHUNK:
                pieces.append(current)
                current = ""
            current = f"{current} {sentence}".strip()
        if current:
            pieces.append(current)
    return pieces


def _day(value: str) -> str:
    return f"{value[:4]}-{value[4:6]}-{value[6:8]}" if re.fullmatch(r"\d{8}", value) else value


def label(_record: Record, body: bytes) -> Summary:
    data = obj(body)
    (item,) = data["results"]
    names = item.get("openfda", {})
    labeler = ", ".join(names.get("manufacturer_name", [])) or "labeler not supplied"
    original = names.get("is_original_packager") == [True]
    drug = ", ".join(names.get("brand_name", []) or names.get("generic_name", [])) or "Drug label"
    # The names as labelled parts: an evidence reply lists the label only when one of them
    # is the drug asked for (evidence_checks.py; the "and" label of 2026-11-26).
    generic = ", ".join(names.get("generic_name", [])) or "not supplied"
    brand = ", ".join(names.get("brand_name", [])) or "not supplied"
    head = (
        f"openFDA drug label · Generic name: {generic} · Brand name: {brand} · "
        f"effective {_day(item['effective_time'])} · version "
        f"{item.get('version', 'not supplied')} · {labeler} "
        f"({'original packager' if original else 'repackager or relabeler'})"
    )
    numbers = ", ".join(names.get("application_number", []))
    setid = item.get("set_id", "")
    fields = [head + (f" · {numbers}" if numbers else "") + f" · set ID {setid}"]
    fields.append(
        f"Label of record: [DailyMed](https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid={setid})"
        " · openFDA says its results are unvalidated."
    )
    shown: list[str] = []
    for key, name in _SECTIONS:
        if text := flat(" ".join(item.get(key, []))):
            text = excerpt(text, _ADVERSE_CHARS) if key == "adverse_reactions" else text
            fields.extend(f"**{name}**: {chunk}" for chunk in _chunks(text))
            shown.append(name)
    known = {key for key, _ in _SECTIONS} | {"openfda", "set_id", "id", "version"}
    rest = [k.replace("_", " ") for k in item if k not in known and not k.endswith("_table")]
    rest = [k for k in rest if k not in {"effective time", "spl product data elements"}]
    if rest:
        fields.append(f"Not in this reading: {len(rest)} other sections ({', '.join(rest)}).")
    return Summary(f"{drug} · {labeler}", tuple(fields), tuple(shown))


def recalls(_record: Record, body: bytes) -> Summary:
    data = obj(body)
    rows: list[dict[str, Any]] = data["results"]
    meta = data.get("meta", {})
    total = meta.get("results", {}).get("total", len(rows))
    fields = [
        f"openFDA drug recall (enforcement) reports · {total} matching · data updated "
        f"{meta.get('last_updated', 'date not supplied')} · newest report first"
    ]
    for row in rows[:15]:
        fields.append(
            " · ".join(
                filter(
                    None,
                    (
                        _day(str(row.get("report_date", ""))),
                        row.get("classification"),
                        row.get("status"),
                        row.get("recalling_firm"),
                        excerpt(str(row.get("product_description", "")), 140),
                        "Reason: " + excerpt(str(row.get("reason_for_recall", "")), 160),
                        row.get("recall_number"),
                    ),
                )
            )
        )
    if total > min(len(rows), 15):
        fields.append(f"{total - min(len(rows), 15)} more reports of this search left out.")
    if not rows:
        fields.append("No recall report matched.")
    return Summary("openFDA drug recall reports", tuple(fields), ("report date", "class"))


def _utc(ms: object) -> str:
    if not isinstance(ms, int | float):
        raise ValueError("Missing event time")
    return datetime.fromtimestamp(ms / 1000, UTC).strftime("%Y-%m-%d %H:%M UTC")


def quakes(record: Record, body: bytes) -> Summary:
    data = obj(body)
    events: list[dict[str, Any]] = data["features"]
    meta = data["metadata"]
    limit = re.search(r"[?&]limit=(\d+)", record.endpoint)
    fields = [
        f"USGS earthquake catalog · {len(events)} events since {record.key} · generated "
        f"{_utc(meta['generated'])} · newest first as the query orders them"
    ]
    for event in events[:25]:
        p = event["properties"]
        depth = event["geometry"]["coordinates"][2]
        fields.append(
            f"M {p['mag']} · {_utc(p['time'])} · {p.get('place') or 'place not named'} · "
            f"depth {depth} km · {p.get('status', '')} · [{event['id']}]({p['url']})"
        )
    if len(events) > 25:
        fields.append(f"{len(events) - 25} more events left out; the publisher data has them.")
    if limit and len(events) >= int(limit[1]):
        fields.append(f"The query asked for at most {limit[1]} events: there may be more.")
    if not events:
        fields.append("No earthquake matched in this window and area.")
    return Summary("USGS earthquakes", tuple(fields), ("magnitude", "time", "place", "depth"))


def rates(record: Record, body: bytes) -> Summary:
    data = obj(body)
    structure = data["structure"]
    days = [v["id"] for v in structure["dimensions"]["observation"][0]["values"]]
    dimensions = structure["dimensions"]["series"]
    position = [d["id"] for d in dimensions].index("CURRENCY")
    currencies = dimensions[position]
    titles = {a["id"]: a["values"] for a in structure["attributes"]["series"]}
    note = next((v[0]["name"] for v in [titles.get("TITLE_COMPL", [])] if v), "")
    fields = [f"ECB euro reference exchange rates · latest {days[-1]}"]
    latest: list[tuple[str, str, str, float]] = []
    for key, series in data["dataSets"][0]["series"].items():
        currency = currencies["values"][int(key.split(":")[position])]
        values = [(days[int(i)], v[0]) for i, v in series["observations"].items() if v[0]]
        values.sort(reverse=True)
        observed = " · ".join(f"{day}: {value:g}" for day, value in values)
        fields.append(f"{currency['name']} per euro ({currency['id']}): {observed}")
        if values:
            day, value = values[0]
            latest.append((currency["id"], currency["name"], day, value))
            fields.append(
                f"Per {currency['name']}: {1 / value:.6g} euro on {day} (1 / {value:g}, "
                "computed here)"
            )
    # In the order the record names the currencies ("D.USD+JPY..."): yen per US dollar.
    asked = record.key.split(".")[1].split("+")
    latest.sort(key=lambda item: asked.index(item[0]) if item[0] in asked else len(asked))
    fields.extend(_crosses(latest))
    fields.append(
        (note + ". " if note else "")
        + "A daily reference rate published for information, not a live or trading quote."
    )
    return Summary("ECB euro reference exchange rates", tuple(fields), ("date", "rate"))


def _crosses(latest: list[tuple[str, str, str, float]]) -> list[str]:
    """Each pair of currencies against each other, from two rates of the same day."""
    lines = []
    for i, (_code, name, day, value) in enumerate(latest):
        for other, _, other_day, other_value in latest[i + 1 :]:
            if day == other_day:
                lines.append(
                    f"Per {name}: {other_value / value:.6g} {other} on {day} "
                    f"({other_value:g} / {value:g}, computed here from the two reference rates)"
                )
    return lines
