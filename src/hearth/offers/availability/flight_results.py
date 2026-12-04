"""Render agreement on one-way itineraries and separately identified independent fares."""

from collections.abc import Callable
from decimal import Decimal

from hearth.models import Document
from hearth.offers.availability.airports import selected_airports
from hearth.offers.availability.compare import FareKey, google_fares
from hearth.offers.availability.diagnosis import removed
from hearth.offers.availability.fares import fares
from hearth.offers.availability.google import google_offers
from hearth.offers.availability.offers import Offer
from hearth.offers.availability.query import Lookup
from hearth.offers.availability.result import current, primary, refusal, rows_reply, source
from hearth.output.reply_text import _delimiters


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


def _filter_reason(trip: Lookup, read: Callable[[Lookup], list[Offer]]) -> str:
    # Recheck the same captured cards. A source may already have applied these filters.
    fields = [name for name in ("max_price", "max_stops") if getattr(trip, name) is not None]
    for name in fields:
        if rows := read(trip.model_copy(update={name: None})):
            return removed(name, len(rows))
    if len(fields) == 2 and (rows := read(trip.model_copy(update=dict.fromkeys(fields)))):
        return removed("max_price and max_stops", len(rows))
    return ""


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
        why = _filter_reason(trip, lambda req: google_offers(req, other, groups))
        headers.append("Google Flights: " + (why or "no matching dated fares on the source."))
    return headers, offers, matches


def _primary_fares(trip: Lookup, doc: Document | None, dates: str) -> tuple[list[str], list[Offer]]:
    header: list[str] = []
    rows: list[Offer] = []
    if doc is None:
        header.append("KAYAK cooling down after an unfinished read.")
    else:
        header.append(source(trip.url, doc))
        if why := refusal(doc):
            header.append("KAYAK: " + why)
        elif primary(trip, doc):
            rows, basis = kayak_offers(trip, doc)
            header.append(f"{dates} · {basis}")
            if not rows and (why := _filter_reason(trip, lambda req: kayak_offers(req, doc)[0])):
                header.append("KAYAK: " + why)
    return header, rows


def _carrier_scope(source: str, rows: list[Offer]) -> str:
    # The cheapest five may all name one airline even when others have dated fares.
    cheapest: dict[str, Decimal] = {}
    for row in rows:
        if row.carrier:
            cheapest[row.carrier] = min(cheapest.get(row.carrier, row.price), row.price)
    amounts = ", ".join(f"{name} {price}" for name, price in sorted(cheapest.items()))
    return f"{source} outbound airlines in readable fares (lowest USD): {amounts}."


def flight_reply(trip: Lookup, doc: Document | None, other: Document | None) -> str:
    dates = str(trip.start) + (f" to {trip.end}" if trip.end else " one way")
    header, rows = _primary_fares(trip, doc, dates)
    if not trip.compare and rows:
        return rows_reply(
            trip,
            doc,
            header,
            rows,
            [
                _carrier_scope("KAYAK", rows),
                "Other outbound airlines have no confirmed fare in this read.",
            ],
            source="KAYAK",
        )

    other_headers, second, matches = _second_source(trip, other, doc)
    header.extend(other_headers)
    has_fares = bool(rows or second)
    notes = []
    if has_fares:
        begin, end = _delimiters("offer details")
        notes.append(begin)
        if rows:
            notes.append(_carrier_scope("KAYAK", rows))
        if second:
            google_basis = "Google Flights (return unselected)" if trip.end else "Google Flights"
            notes.append(_carrier_scope(google_basis, second))
        notes.extend(["Other outbound airlines have no confirmed fare in this read.", end])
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
            "Google does not show stops on the return leg. Run a one-way comparison per leg."
            if trip.max_stops is not None
            else "no verified second fare."
        )
        notes.append("Round-trip comparison unsupported on this read: " + reason)
    if not has_fares:
        notes.append(f"No confirmed options for {trip.origin}→{trip.destination} on {dates}.")
    return "\n".join(header + notes)
