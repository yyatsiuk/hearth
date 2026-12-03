"""Room identity, occupancy, price and terms must all belong to one dated property card."""

import re
from decimal import Decimal
from urllib.parse import parse_qs, unquote_plus, urlsplit

from pydantic import TypeAdapter, ValidationError

from hearth.models import Document
from hearth.offers.availability.diagnosis import place_mismatch, select
from hearth.offers.availability.offers import HotelProperty, Offer, OfferLink, average, stated_taxes
from hearth.offers.availability.places import (
    city_key,
    location_components,
    place_parts,
    same_locality,
)
from hearth.offers.availability.query import Lookup
from hearth.offers.availability.room_state import (
    CardPlace,
    CardQuote,
    RoomFact,
    RoomState,
    place_key,
    property_url,
)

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


def _place(
    trip: Lookup, name: str, location: str, distance: str, path: str, title: str = ""
) -> bool:
    requested = trip.stay_place
    if trip.property_name and name.casefold() not in {
        trip.property_name.casefold(),
        trip.location_query.casefold(),
        f"{trip.property_name} {requested.city}".casefold(),
    }:
        return False
    # The property's public path identifies its country even on a city-only rendered card.
    if requested.country and not path.startswith(f"/hotel/{requested.country}/"):
        return False
    return location_components(requested, location, title=title) and all(
        re.search(rf"(?<!\w){re.escape(part.strip())}(?!\w)", distance, re.I)
        for part in requested.landmark.split(",")
        if part
    )


def _title_place(title: str) -> str:
    matched = re.search(
        r"search results: (.+)\.(?: Book your hotel now!)?$", unquote_plus(title), re.I
    )
    return matched[1] if matched else ""


def booking_title(trip: Lookup, title: str) -> bool:
    # A matched query can be followed by the source's own title suffix.
    if f"search results: {trip.location_query.casefold()}." in unquote_plus(title).casefold():
        return True
    value = _title_place(title)
    if city_key(value) == city_key(trip.location_query):
        return True
    requested = trip.stay_place
    if trip.property_name:
        # Some completed titles shorten the search to the named property and its city.
        return city_key(value) == city_key(f"{trip.property_name} {requested.city}")
    if requested.landmark:
        return False
    return same_locality(requested, place_parts(value))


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
    trip: Lookup,
    facts: dict[tuple[str, str], RoomFact],
    places: dict[str, CardPlace],
    title: str,
) -> Offer | str | None:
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
    terms = before.partition("\n#### " + room)[2]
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
        name=name,
        location=location,
        distance=distance,
        score=score,
        count=count,
        url=property_url(url),
    )
    return _offer(trip, card_place, quote, fact, path, title=title, policy=policy)


def _room_filter(
    trip: Lookup, place: CardPlace, quote: CardQuote, nightly: Decimal, meal: bool
) -> str:
    if trip.max_price and nightly > trip.max_price:
        return "max_price"
    if trip.distance_m and not _near(trip.distance_m, place.distance):
        return "distance_m"
    if trip.min_rating and (not place.score or float(place.score) < trip.min_rating):
        return "min_rating"
    if trip.free_cancellation and not quote.cancel:
        return "free_cancellation"
    if trip.breakfast and not meal:
        return "breakfast"
    return ""


def _offer(
    trip: Lookup,
    place: CardPlace,
    quote: CardQuote,
    fact: RoomFact | None,
    path: str,
    *,
    title: str = "",
    policy: str = "",
) -> Offer | str | None:
    if fact and (
        fact.name != place.name
        or fact.room != quote.room
        or quote.amount not in (fact.rounded, fact.total)
    ):
        return None
    if quote.missing_filters and not trip.property_name:
        return None
    if not _place(trip, place.name, place.location, place.distance, path, title):
        return (
            "property_name"
            if trip.property_name
            and place.name.casefold()
            not in {trip.property_name.casefold(), trip.location_query.casefold()}
            else "destination"
        )
    assert trip.end is not None  # stays() already checked the checkout date.
    nights = (trip.end - trip.start).days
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
    if rejected := _room_filter(trip, place, quote, total / nights, meal):
        return rejected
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
        hotel=HotelProperty(path, place.name.casefold()),
        link=OfferLink("Property page", place.url) if place.url else None,
    )


def _places(doc: Document) -> dict[str, CardPlace]:
    try:
        return TypeAdapter(dict[str, CardPlace]).validate_json(doc.meta.get("travel_places", "{}"))
    except ValidationError:
        return {}


def named_unavailable(trip: Lookup, doc: Document) -> HotelProperty | None:
    title = _title_place(doc.title or "")
    if not trip.property_name or not booking_title(trip, doc.title or ""):
        return None
    requested = [str(trip.start), str(trip.end), str(trip.adults), "0", "1"]
    identities: set[HotelProperty] = set()
    for key, place in _places(doc).items():
        parts = key.split("|")
        if len(parts) != 7 or parts[1:-1] != requested:
            continue
        if _place(trip, place.name, place.location, place.distance, parts[0], title):
            if not place.unavailable or place.quote:
                return None
            identities.add(HotelProperty(parts[0], place.name.casefold()))
    return next(iter(identities)) if len(identities) == 1 else None


def stays(trip: Lookup, doc: Document) -> tuple[list[Offer], str]:
    title = _title_place(doc.title or "")
    if not trip.end or not booking_title(trip, doc.title or ""):
        return [], place_mismatch(trip)
    if not trip.property_name and not re.search(
        r"(?im)^## Property Type\n\n\[x\]\n\nHotels$", doc.markdown
    ):
        return [], "The source did not confirm a hotel search for this destination."
    nights = (trip.end - trip.start).days
    duration = f"{nights} night{'s' if nights != 1 else ''}"
    occupancy = f"{duration}, {trip.adults} adult{'s' if trip.adults != 1 else ''}"
    state = _state(trip, doc)
    facts = {(r.path, r.block_id): r for r in state.offers} if state else {}
    places = _places(doc)

    ordered: dict[str, Offer | str | None] = dict.fromkeys(places)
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
            ordered[key] = _offer(trip, place, place.quote, fact, parts[0], title=title)
            verified.add(key)
    # Split at every heading so an incomplete adjacent card cannot donate its room or price.
    for card in re.split(r"(?m)^(?=### )", doc.markdown):
        head = _HEADER.match(card)
        if head and (key := place_key(head[2])) and key not in verified:
            ordered[key] = _rate(card, occupancy, trip, facts, places, title)
    return select(
        trip, ordered.values(), missing="The source supplied no verifiable dated room offers."
    )
