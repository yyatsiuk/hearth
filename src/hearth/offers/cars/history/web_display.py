"""Fit vehicle history flags and dated, linked observations into one short reply."""

import re
from hashlib import blake2s
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from hearth.offers.cars.contracts import Ref
from hearth.offers.cars.history.observations import Observation, no_accident
from hearth.offers.cars.history.timeline import price_text, spotlight, states_seen
from hearth.offers.cars.render_text import _text
from hearth.output.reply_text import _delimiters
from hearth.tools.caller import words

if TYPE_CHECKING:
    from hearth.offers.cars.history.display import HistoryReport

# Prefer the state service where verified. The state agency directory covers other states.
_NICB = "https://www.nicb.org/vincheck"
_STATE_AGENCIES = "https://www.usa.gov/state-motor-vehicle-services"
_TITLE_CHECKS = {
    "CA": "https://www.dmv.ca.gov/portal/vehicle-registration/titles/",
    "FL": "https://services.flhsmv.gov/MVCheckWeb/",
    "NY": "https://dmv.ny.gov/titles/check-a-title-or-lien-status",
    "TN": "https://sos.tn.gov/businesses/services/search-for-motor-vehicle-temporary-liens",
    "TX": "https://www.txdmv.gov/motorists/buying-or-selling-a-vehicle/title-check-look-before-you-buy",
    "WA": "https://dol.wa.gov/vehicles-and-boats/vehicles/vehicle-registration/vehicle-title",
}


def _source(ref: Ref) -> str:
    return f"[{_text(ref.source)}](<{ref.url}>)"


def _links(refs: tuple[Ref, ...]) -> str:
    return " · ".join(dict.fromkeys(map(_source, refs)))


def _event(entry: Observation) -> str:
    fields = [
        f"{entry.day} ({entry.date_kind})" if entry.day else "Date unavailable",
        entry.event,
        f"lot {entry.lot}" if entry.lot else "",
        entry.location or "",
        f"{entry.miles:,} mi" + ("" if entry.exact_mileage else " (uncertain)")
        if entry.miles is not None
        else "",
        f"{entry.price_kind} {price_text(entry.price)}" if entry.price is not None else "",
        entry.seller_type or "",
        f"title {entry.title}" if entry.title else "",
        f"damage {entry.damage}" if entry.damage else "",
        f"{entry.photos} photos" if entry.photos is not None else "",
        *entry.terms,
    ]
    return "- " + " · ".join(map(_text, filter(None, fields))) + " · " + _source(entry.ref)


def _manual(entries: tuple[Observation, ...]) -> str:
    location = next(
        (item.location for item in reversed(entries) if item.day and item.location),
        next((item.location for item in entries if item.location), None),
    )
    last = location.rsplit(", ", 1)[-1].upper() if location else None
    state = f" · [{last} title/liens](<{_TITLE_CHECKS.get(last, _STATE_AGENCIES)}>)" if last else ""
    return f"Manual checks · [NICB theft / total loss](<{_NICB}>){state}."


def _paid(report: "HistoryReport") -> str:
    prices = " · ".join(f"[{c.value}](<{c.refs[0].url}>)" for c in report.paid_menus)
    return (
        "Paid reports can add contracted title and registration, insurer claims, police and "
        f"shop service records · {prices} per report."
    )


def _reports(report: "HistoryReport") -> list[str]:
    result = []
    for item in report.free_reports:
        link = f"[Report](<{item.url}>)"
        if item.status == "paywall":
            publisher = (urlsplit(item.url).hostname or "Report company").removeprefix("www.")
            count = (
                f"{publisher} lists {item.historical_records:,} records for this VIN · "
                if item.historical_records is not None
                else ""
            )
            result.append(f"{count}free report: open it from the [listing page](<{item.listing}>).")
        elif item.summary:
            result.append("Free report · " + " · ".join(map(_text, item.summary)) + " · " + link)
        else:
            result.append(
                f"Free report on the listing: open in a browser · {link} ({_text(item.status)})."
            )
    return result


def _recalls(report: "HistoryReport") -> str:
    result = report.recall
    assert result is not None
    if result.open_count is None:
        return f"Open recalls for this VIN: {_source(result.ref)} (opens the official lookup)"
    flag = "Flag · " if result.open_count else ""
    return f"{flag}{result.open_count} open recalls for this VIN · {_source(result.ref)}"


def _recall_details(report: "HistoryReport") -> list[str]:
    if not (lookup := report.recall):
        return []
    return [
        " · ".join(
            map(
                _text,
                filter(
                    None,
                    (
                        str(item.date) if item.date else "",
                        f"NHTSA {item.nhtsa_number}",
                        f"manufacturer {item.manufacturer_number}"
                        if item.manufacturer_number
                        else "",
                        item.status,
                        item.summary,
                    ),
                ),
            )
        )
        + " · "
        + _source(lookup.ref)
        for item in lookup.recalls
    ]


def _listing_badges(entries: tuple[Observation, ...]) -> str:
    shown: dict[tuple[str, ...], list[Ref]] = {}
    observed: dict[str, set[str]] = {}
    for entry in entries:
        facts = (
            ("owners", entry.owners, f"{entry.owners} owners"),
            ("accident or damage", entry.accident, entry.accident or ""),
            ("use", entry.use_type, f"use {entry.use_type}"),
            ("title", entry.title, f"title {entry.title}"),
            ("service records", entry.service_records, f"{entry.service_records} service records"),
        )
        values = []
        for key, field, text in facts:
            if field is None:
                continue
            normalized = str(field).lower()
            if key == "accident or damage":
                clear = no_accident(normalized)
                if count := re.match(r"^\d+(?= accidents?\b)", normalized):
                    observed.setdefault("accident count", set()).add(count[0])
                normalized = "none reported" if clear else "reported"
            if key == "title" and normalized.removesuffix(" title") in {"clean", "clear"}:
                normalized = "clean"
            observed.setdefault(key, set()).add(normalized)
            values.append(_text(text))
        if values:
            label = " / ".join(entry.history_companies)
            group = (*values, *((label,) if label else ()))
            shown.setdefault(group, []).append(entry.ref)
    if not shown:
        return "Listing history badges unavailable."
    disagree = ", ".join(key for key, values in observed.items() if len(values) > 1)
    prefix = f"Listing history (sources differ on {disagree})" if disagree else "Listing history"
    readings = (" · ".join((*values, _links(tuple(refs)))) for values, refs in shown.items())
    return prefix + " · " + " | ".join(readings)


def render_web(
    report: "HistoryReport", model_sections: list[tuple[str, str]], limit: int, cutoff: int
) -> str:
    header = f"Vehicle history · {report.vin}"
    assert report.web is not None
    counts = report.web
    states = states_seen(report.timeline)
    coverage = (
        f"Web · {counts.vin_hits}/{counts.search_results} results carried VIN · "
        f"{counts.pages_read}/{counts.attempts} pages read · {counts.verified_pages} VIN-verified"
    )
    if counts.search_incomplete:
        coverage += " · search incomplete"
    core = [
        coverage,
        _recalls(report),
        _manual(report.timeline),
        _paid(report),
        "Absence of public records does not establish a clean history.",
    ]
    flags = [
        ("Flag · " if note.priority >= 90 else "") + _text(note.text) + " · " + _links(note.refs)
        for note in report.timeline_notes
        if note.priority
    ]
    other = [
        _text(note.text) + " · " + _links(note.refs)
        for note in report.timeline_notes
        if not note.priority
    ]
    refusal_by_host = {
        item.source: item for item in reversed(report.coverage) if item.status == "refused"
    }
    refusal = []
    if refusal_by_host:
        sources = ", ".join(_text(source) for source in refusal_by_host)
        refusal = [f"Sources refused · {sources}"]
    listing = _listing_badges(report.timeline)
    details = [
        section
        for key, section in model_sections
        if key not in {"listing", "odometer", "auction", "red_flag"}
    ]
    first = [*_recall_details(report), *_reports(report), listing, *refusal]
    extra = [*first, *other, *report.notes, *details]
    wanted = min(limit, len(report.timeline))
    chosen = wanted

    def reply() -> str:
        items = spotlight(report.timeline, chosen)
        state_unit = "state" if len(states) == 1 else "states"
        timeline_header = (
            f"Timeline · {len(items)} of {len(report.timeline)} observations"
            f" · {len(states)} {state_unit} seen"
            if report.timeline
            else "No verified public vehicle history in these reads."
        )
        shortened = (
            [words("Details shortened.", "Details shortened; use --json.")] if clipped else []
        )
        body = "\n".join([*flags, timeline_header, *map(_event, items), *extra, *core, *shortened])
        start, end = _delimiters(
            "car source observations", blake2s(body.encode(), digest_size=8).hexdigest()
        )
        return "\n".join((header, start, body, end))

    clipped = chosen < len(report.timeline)
    while len(reply()) > cutoff and (extra or chosen or flags):
        clipped = True
        if len(extra) > len(first):
            extra.pop()
        elif chosen:
            chosen -= 1
        elif extra:
            extra.pop()
        elif flags:
            flags.pop()
    rendered = reply()
    return rendered if len(rendered) <= cutoff else header if len(header) <= cutoff else ""
