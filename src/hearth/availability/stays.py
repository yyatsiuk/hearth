"""Room identity, occupancy, price and terms must all belong to one dated property card."""

import re
from decimal import Decimal
from urllib.parse import parse_qs, unquote_plus, urlsplit

from pydantic import TypeAdapter, ValidationError

from hearth.availability.offers import Offer, average, stated_taxes
from hearth.availability.query import Lookup
from hearth.availability.room_state import CardPlace, CardQuote, RoomFact, RoomState, place_key
from hearth.models import Document

_HEADER = re.compile(
    r"^### \[([^\n]{1,200}?) Opens in new window\]\((https://www\.booking\.com/hotel/[^\n]+)\)$",
    re.M,
)
_AMOUNT = r"(?:\d{1,3}(?:,\d{3}){1,2}|\d{1,8})(?:\.\d{2})?"
_CURRENT = re.compile(
    rf"^(?:Price |Original price \${_AMOUNT}\. Current price )\$({_AMOUNT})\.?$", re.M
)
_SCORE = re.compile(r"^\[Scored (\d+(?:\.\d+)?)\n\n\1\n\n[^\n]+\n\n([\d,]+) reviews?\]\(", re.M)
_MAP = re.compile(r"^\[([^\n\[\]]{1,200}?)Show on map\]\(([^)\n]+)\)", re.M)


def _room_link(url: str, trip: Lookup) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    q = parse_qs(parts.query, keep_blank_values=True)
    return (
        parts.scheme == "https"
        and parts.netloc == "www.booking.com"
        and parts.path.startswith("/hotel/")
        and all(
            q.get(k) == [v]
            for k, v in {
                "checkin": str(trip.start),
                "checkout": str(trip.end),
                "group_adults": str(trip.adults),
                "group_children": "0",
                "no_rooms": "1",
            }.items()
        )
    )


def _state(trip: Lookup, doc: Document) -> RoomState | None:
    try:
        state = RoomState.model_validate_json(doc.meta.get("travel_rooms", "{}"))
    except ValidationError:
        return None
    if (state.start, state.end, state.adults, state.rooms, state.children) != (
        trip.start,
        trip.end,
        trip.adults,
        1,
        0,
    ):
        return None
    return state


def _place(trip: Lookup, name: str, location: str, distance: str) -> bool:
    if trip.property_name and name.casefold() not in {
        trip.property_name.casefold(),
        trip.location_query.casefold(),
    }:
        return False
    # A city search can include nearby towns; a landmark query also needs its own distance label.
    *landmarks, city = map(str.strip, trip.destination.casefold().split(","))
    if city not in {s.strip() for s in location.casefold().split(",")}:
        return False
    return not landmarks or all(part in distance.casefold() for part in landmarks)


def _near(limit: int, text: str) -> bool:
    match = re.match(r"(\d+(?:,\d{3})*(?:\.\d+)?) (mile|km|kilometer|m|yard)s? from ", text, re.I)
    if not match:
        return False
    metres = {"mile": 1609.344, "yard": 0.9144, "km": 1000, "kilometer": 1000, "m": 1}
    return float(match[1].replace(",", "")) * metres[match[2].lower()] <= limit


def _priced_room(
    card: str, trip: Lookup, occupancy: str
) -> tuple[str, str, str, str, str, Decimal] | None:
    head = _HEADER.match(card)
    if not head or not _room_link(head[2], trip):
        return None
    body, marker, button = card.partition("\n[See availability](")
    if (
        not marker
        or re.search(r"members-only|sign in for", body, re.I)
        or (not trip.property_name and "Missing filters:" in body)
    ):
        return None
    path = urlsplit(head[2]).path
    target = button.partition("\n")[0].removesuffix(")")
    if not _room_link(target, trip) or urlsplit(target).path != path:
        return None
    block_id = parse_qs(urlsplit(head[2]).query).get("matching_block_id")
    if block_id != parse_qs(urlsplit(target).query).get("matching_block_id"):
        return None
    before, sep, after = body.partition(f"\n{occupancy}\n")
    rooms = re.findall(r"^#### ([^\n]{1,160})$", before, re.M)
    amounts = _CURRENT.findall(after)
    if not sep or len(rooms) != 1 or len(amounts) != 1:
        return None
    return head[1], head[2], before, after, rooms[0], Decimal(amounts[0].replace(",", ""))


def _rate(
    card: str,
    occupancy: str,
    nights: int,
    trip: Lookup,
    facts: dict[tuple[str, str], RoomFact],
    places: dict[str, CardPlace],
) -> Offer | None:
    quoted = _priced_room(card, trip, occupancy)
    if quoted is None:
        return None
    heading, url, before, after, room, total = quoted
    path = urlsplit(url).path
    identity = parse_qs(urlsplit(url).query).get("matching_block_id", [""])[0]
    name = heading.removesuffix(" Ad").replace(r"\&", "&")
    label = room.replace(r"\&", "&")
    fact = facts.get((path, identity))
    place = places.get(place_key(url))
    if place and place.name != name:
        place = None
    mapped = _MAP.search(before)
    location = fact.location if fact else ""
    if mapped and _room_link(mapped[2], trip) and urlsplit(mapped[2]).path == path:
        location = mapped[1]
    if place:
        location = place.location or location
    distance = (place.distance if place else "") or (fact.distance if fact else "")
    parsed_score = _SCORE.search(before)
    score = parsed_score[1] if parsed_score else (place.score if place else "")
    count = parsed_score[2] if parsed_score else (place.count if place else "")
    terms = before.split("#### " + room + "\n", 1)[1]
    cancel = bool(re.search(r"(?im)^- (?:\*\*)?free cancellation\b", terms))
    meal = "Breakfast included" in terms or bool(fact and fact.meal == "Breakfast included")
    tax_line = re.search(
        rf"(?im)^\+ [$]{_AMOUNT} taxes and (?:fees|charges)$",
        after,
    )
    tax = tax_line[0].lower() if tax_line else stated_taxes(after.splitlines())
    stated = re.search(
        r"(?im)^- (?:\*\*)?(free cancellation(?: (?:until|before) [^\n*]{1,65})?)", terms
    )
    policy = stated[1].lower() if stated else ""
    quote = CardQuote(
        room=label,
        amount=total,
        occupancy=occupancy,
        cancel=cancel,
        meal=meal,
        prepay="No prepayment needed" in terms,
        nonrefundable="non-refundable" in terms.casefold(),
        missing_filters="Missing filters:" in before,
        sponsored=heading.endswith(" Ad"),
        tax=tax,
    )
    card_place = CardPlace(
        name=name, location=location, distance=distance, score=score, count=count
    )
    return _offer(trip, nights, card_place, quote, fact, policy=policy)


def _offer(
    trip: Lookup,
    nights: int,
    place: CardPlace,
    quote: CardQuote,
    fact: RoomFact | None,
    *,
    policy: str = "",
) -> Offer | None:
    if fact and (
        fact.name != place.name
        or fact.room != quote.room
        or quote.amount not in (fact.rounded, fact.total)
    ):
        return None
    if (quote.missing_filters and not trip.property_name) or not _place(
        trip, place.name, place.location, place.distance
    ):
        return None
    base = fact.total if fact else quote.amount
    total = base
    tax = quote.tax
    if fact and fact.charges:
        charges = fact.charges
        if charges.excluded:
            total += charges.excluded
            tax = f"{base} quote + {charges.excluded} charges"
            if charges.included:
                tax += f" ({charges.included} already included)"
        elif charges.included:
            tax = f"{charges.included} charges included"
        if charges.included or charges.excluded:
            if quote.tax != "taxes/fees not stated" and not quote.tax.startswith("+"):
                tax += f" · quote {quote.tax}"
            else:
                tax += " · tax breakdown not stated"
    elif added := re.fullmatch(rf"\+ \$({_AMOUNT}) taxes and (?:fees|charges)", tax):
        extra = Decimal(added[1].replace(",", ""))
        total += extra
        tax = f"{base} quote + {extra} taxes/fees"
    meal = quote.meal or bool(fact and fact.meal == "Breakfast included")
    if (
        (trip.max_price and total > trip.max_price * nights)
        or (trip.distance_m and not _near(trip.distance_m, place.distance))
        or (trip.min_rating and (not place.score or float(place.score) < trip.min_rating))
        or (trip.free_cancellation and not quote.cancel)
        or (trip.breakfast and not meal)
    ):
        return None
    if quote.cancel:
        policy = (
            ("free cancellation until " + fact.cancellation)
            if fact and fact.cancellation
            else (policy or "free cancellation")
        )
    elif quote.nonrefundable:
        policy = "non-refundable"
    detail = [
        f"{average(total, nights)}/night",
        place.name + (" (ad)" if quote.sponsored else ""),
        quote.room,
        f"{place.score}/10 ({place.count})" if place.score else "",
        place.distance,
        policy,
        "breakfast included" if meal else "",
        "no prepayment" if quote.prepay else "",
    ]
    return Offer(
        total,
        " · ".join(filter(None, detail)),
        tax,
    )


def _places(doc: Document) -> dict[str, CardPlace]:
    try:
        return TypeAdapter(dict[str, CardPlace]).validate_json(doc.meta.get("travel_places", "{}"))
    except ValidationError:
        return {}


def named_unavailable(trip: Lookup, doc: Document) -> bool:
    if not trip.property_name:
        return False
    requested = [str(trip.start), str(trip.end), str(trip.adults), "0", "1"]
    matches = [
        place
        for key, place in _places(doc).items()
        if key.split("|")[1:-1] == requested
        and _place(trip, place.name, place.location, place.distance)
    ]
    return bool(matches) and all(place.unavailable and not place.quote for place in matches)


def stays(trip: Lookup, doc: Document) -> list[Offer]:
    title = unquote_plus(doc.title or "").casefold()
    if not trip.end or f"search results: {trip.location_query.casefold()}." not in title:
        return []
    if not trip.property_name and not re.search(
        r"(?im)^## Property Type\n\n\[x\]\n\nHotels$", doc.markdown
    ):
        return []
    nights = (trip.end - trip.start).days
    duration = f"{nights} night{'s' if nights != 1 else ''}"
    occupancy = f"{duration}, {trip.adults} adult{'s' if trip.adults != 1 else ''}"
    state = _state(trip, doc)
    facts = {(r.path, r.block_id): r for r in state.offers} if state else {}
    places = _places(doc)

    ordered: dict[str, Offer | None] = dict.fromkeys(places)
    verified: set[str] = set()
    for key, place in places.items():
        parts = key.split("|")
        if (
            len(parts) == 7
            and parts[1:-1] == [str(trip.start), str(trip.end), str(trip.adults), "0", "1"]
            and place.quote
            and place.quote.occupancy == occupancy
            and (fact := facts.get((parts[0], parts[-1])))
        ):
            ordered[key] = _offer(trip, nights, place, place.quote, fact)
            verified.add(key)
    # Split at every heading so an incomplete adjacent card cannot donate its room or price.
    for card in re.split(r"(?m)^(?=### )", doc.markdown):
        head = _HEADER.match(card)
        if head and (key := place_key(head[2])) and key not in verified:
            ordered[key] = _rate(card, occupancy, nights, trip, facts, places)
    return list(dict.fromkeys(row for row in ordered.values() if row is not None))
