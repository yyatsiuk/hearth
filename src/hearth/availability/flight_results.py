"""Render agreement on one-way itineraries and separately identified independent fares."""

from hearth.availability.airports import selected_airports
from hearth.availability.compare import FareKey, google_fares
from hearth.availability.fares import fares
from hearth.availability.google import google_offers
from hearth.availability.offers import Offer
from hearth.availability.query import Lookup
from hearth.availability.result import current, primary, refusal, rows_reply, source
from hearth.document_output import _delimiters
from hearth.models import Document


def kayak_offers(trip: Lookup, doc: Document) -> tuple[list[Offer], str]:
    rows = fares(trip, doc)
    if trip.max_price is not None:
        rows = [r for r in rows if r.price <= trip.max_price]
    route = f"{str(trip.origin).upper()}→{trip.destination.upper()}"
    if trip.end:
        route += f" / {trip.destination.upper()}→{str(trip.origin).upper()}"
    basis = f"{route} · USD per person · 1 adult · local times · KAYAK taxes/fees not stated"
    if "do not include baggage fees" in doc.markdown:
        basis += " · bag fees extra unless shown"
    endpoints = (str(trip.origin).upper(), trip.destination.upper())
    groups = [selected_airports(c, doc.meta) for c in endpoints]
    if any(g != (code,) for g, code in zip(groups, endpoints, strict=True)):
        basis += " · airports " + "→".join("/".join(g) for g in groups)
    return rows, basis


def _comparison(
    options: list[Offer], matches: set[FareKey], *, unavailable: bool
) -> tuple[list[Offer], str]:
    kept = [row for row in options if row.key in matches]
    dropped = [row for row in options if row.key not in matches]
    if not dropped:
        return kept, "Dropped 0."
    low = min(dropped, key=lambda row: row.price)
    assert low.key
    prices = sorted({key.usd for key in matches if key[:-1] == low.key[:-1]})
    google = "/".join(str(v) for v in prices) or (
        "unavailable" if unavailable else "no matching schedule price"
    )
    return kept, (
        f"Dropped {len(dropped)} from agreement. Cheapest: {low.carrier or low.key.carrier} "
        f"{low.key.times}, "
        f"{low.key.stops} · KAYAK {low.price}, Google {google}."
    )


def _second_source(
    trip: Lookup, other: Document | None, kayak: Document | None
) -> tuple[list[str], list[Offer], set[FareKey]]:
    if other is None:
        return ["Google Flights unread or cooling down."], [], set()
    headers = [source(trip.comparison_url, other)]
    if issue := refusal(other):
        return [*headers, "Google Flights: " + issue], [], set()
    if not current(trip, other, trip.comparison_url):
        return [*headers, "Google Flights did not confirm the requested search."], [], set()

    origin, dest = str(trip.origin).upper(), trip.destination.upper()
    groups = None
    if (
        kayak
        and primary(trip, kayak)
        and "travel_airports_" + origin in kayak.meta
        and "travel_airports_" + dest in kayak.meta
    ):
        groups = selected_airports(origin, kayak.meta), selected_airports(dest, kayak.meta)
    offers = google_offers(trip, other, groups)
    matches = {r.key for r in offers if r.key is not None}
    if not trip.end and "travel_google" not in other.meta:
        # Already-open readers can supply the previous Markdown-only comparison.
        matches = google_fares(other, trip.start)
    if not offers and not matches and not (trip.end and trip.max_stops is not None):
        headers.append("Google Flights supplied no matching dated fares.")
    return headers, offers, matches


def flight_reply(trip: Lookup, doc: Document | None, other: Document | None) -> str:
    header: list[str] = []
    rows: list[Offer] = []
    dates = str(trip.start) + (f" to {trip.end}" if trip.end else " one way")
    if doc is None:
        header.append("KAYAK cooling down after an unfinished read.")
    else:
        header.append(source(trip.url, doc))
        if why := refusal(doc):
            header.append("KAYAK: " + why)
        elif primary(trip, doc):
            rows, basis = kayak_offers(trip, doc)
            header.append(f"{dates} · {basis}")
    if not trip.compare and rows:
        notes = []
        if (
            trip.max_stops == 0
            and doc
            and any(
                selected_airports(c.upper(), doc.meta) != (c.upper(),)
                for c in (str(trip.origin), trip.destination)
            )
        ):
            carriers = list(dict.fromkeys(r.carrier for r in rows))
            notes.append(
                "Nonstop fares listed under: "
                + ", ".join(carriers[:12])
                + (f" (+{len(carriers) - 12} more)" if len(carriers) > 12 else "")
            )
        return rows_reply(trip, doc, header, rows, notes, source="KAYAK")

    other_headers, second, matches = _second_source(trip, other, doc)
    header.extend(other_headers)
    has_fares = bool(rows or second)
    notes = []
    remaining = trip.limit
    if trip.compare and rows and second:
        notes.append(
            f"Lowest readable USD: KAYAK {min(r.price for r in rows)}, "
            f"Google Flights {min(r.price for r in second)}."
        )
    if trip.compare and not trip.end and rows:
        kept, note = _comparison(rows, matches, unavailable=not matches)
        if kept:
            notes.append(
                rows_reply(
                    trip,
                    doc,
                    ["Google includes required taxes and fees. Fare class and bags from KAYAK."],
                    kept,
                    [note],
                    source="KAYAK + Google Flights",
                    matched=True,
                )
            )
        else:
            begin, end = _delimiters("offer details")
            notes.extend(["No independently matched fares.", begin, note, end])
        remaining -= min(len(kept), trip.limit)
        rows = [r for r in rows if r.key not in matches]
        shared_keys = {r.key for r in kept}
        second = [r for r in second if r.key not in shared_keys]
    remaining_trip = trip.model_copy(update={"limit": remaining}) if remaining else trip
    if rows and remaining:
        notes.append(rows_reply(remaining_trip, doc, [], rows, [], source="KAYAK"))
    if second and remaining:
        scope = "round-trip total, outbound shown, return leg unselected" if trip.end else "one way"
        notes.append(
            rows_reply(
                remaining_trip,
                other,
                [
                    f"{dates} · Google Flights · {scope} · USD, 1 adult"
                    " · required taxes and fees included"
                ],
                second,
                [],
                source="Google Flights",
            )
        )
    elif trip.compare and trip.end:
        reason = (
            "Google does not show stops on the return leg."
            if trip.max_stops is not None
            else "no verified second fare."
        )
        notes.append("Round-trip comparison unsupported on this read: " + reason)
    if not has_fares:
        notes.append("No confirmed options matched the dates, party, place and filters.")
    return "\n".join(header + notes)
