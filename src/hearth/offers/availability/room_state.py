"""Read only the public fields of Booking's search result and its single quoted room."""

from __future__ import annotations

import json
import re
from datetime import date
from decimal import Decimal
from itertools import islice
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit

from pydantic import AliasPath, BaseModel, ConfigDict, Field, ValidationError

from hearth.offers.availability.dom import text_content, walk
from hearth.offers.availability.offers import at, stated_taxes

if TYPE_CHECKING:
    from hearth.engine.snapshot.model import Node


class Charges(BaseModel):
    model_config = ConfigDict(frozen=True)
    included: Decimal
    excluded: Decimal


class RoomFact(BaseModel):
    model_config = ConfigDict(frozen=True, str_max_length=300)
    path: str
    name: str
    room: str
    block_id: str
    rounded: Decimal
    total: Decimal
    location: str
    distance: str = ""
    cancellation: str = ""
    meal: str = ""
    charges: Charges | None = None


class RoomState(BaseModel):
    model_config = ConfigDict(frozen=True)
    start: date
    end: date
    adults: int
    rooms: int
    children: int
    offers: tuple[RoomFact, ...]


class _Search(BaseModel):
    start: date = Field(validation_alias=AliasPath("searchMeta", "dates", "checkin"))
    end: date = Field(validation_alias=AliasPath("searchMeta", "dates", "checkout"))
    adults: int = Field(validation_alias=AliasPath("searchMeta", "nbAdults"))
    rooms: int = Field(validation_alias=AliasPath("searchMeta", "nbRooms"))
    children: int = Field(validation_alias=AliasPath("searchMeta", "nbChildren"))
    results: list[dict[str, object]]


def short(value: object) -> str:
    return value if isinstance(value, str) and len(value) <= 300 and value.isprintable() else ""


def dollars(value: object) -> Decimal | None:
    if isinstance(value, str) and re.fullmatch(
        r"\$(?:\d{1,8}|\d{1,3}(?:,\d{3}){1,2})(?:\.\d{2})?", value
    ):
        return Decimal(value[1:].replace(",", ""))
    return None


def _charges(price: object) -> Charges | None:
    items = at(price, "excludedCharges", "excludeChargesList")
    if not isinstance(items, list) or not items:
        return None
    sums: dict[str, Decimal] = {}
    for charge in items:
        how = at(charge, "chargeInclusion")
        amount = dollars(at(charge, "amountPerStay", "amount"))
        if (
            how not in ("EXCLUDED", "INCLUDED")
            or amount is None
            or at(charge, "amountPerStay", "currency") != "USD"
        ):
            return None
        label = str(how).lower()
        sums[label] = sums.get(label, Decimal(0)) + amount
    return Charges(
        included=sums.get("included", Decimal(0)), excluded=sums.get("excluded", Decimal(0))
    )


def _block_id(block: object) -> str:
    keys = ("roomId", "policyGroupId", "occupancy", "mealPlanId", "packageId", "bundleId")
    parts = [str(at(block, "blockId", key)) for key in keys]
    if not all(re.fullmatch(r"[0-9]{1,20}", part) for part in parts):
        return ""
    return "_".join(parts[:-1] if parts[-1] == "0" else parts)


def _room(item: dict[str, object]) -> RoomFact | None:
    blocks = item.get("blocks")
    units = at(item, "matchingUnitConfigurations", "unitConfigurations")
    if not (
        isinstance(blocks, list)
        and len(blocks) == 1
        and isinstance(units, list)
        and len(units) == 1
    ):
        return None
    block, unit = blocks[0], units[0]
    uid = at(unit, "unitId")
    identity = _block_id(block)
    if not identity or not isinstance(uid, int) or str(uid) != at(block, "blockId", "roomId"):
        return None
    prop = item.get("basicPropertyData")
    country, slug = short(at(prop, "location", "countryCode")), short(at(prop, "pageName"))
    if not re.fullmatch("[a-z]{2}", country) or not re.fullmatch("[a-zA-Z0-9_-]{1,240}", slug):
        return None
    price = item.get("priceDisplayInfoIrene")
    stay = at(price, "displayPrice", "amountPerStay")
    value, rounded = dollars(at(stay, "amount")), dollars(at(stay, "amountRounded"))
    if at(stay, "currency") != "USD" or value is None or rounded is None:
        return None
    if (
        item.get("nonMatchingFlexibleFilterOptions")
        or at(item, "recommendedDate", "checkin")
        or at(item, "soldOutInfo", "isSoldOut") is not False
    ):
        return None
    return RoomFact(
        path=f"/hotel/{country}/{slug}.html",
        name=short(at(item, "displayName", "text")),
        room=short(at(unit, "name")),
        block_id=identity,
        rounded=rounded,
        total=value,
        location=short(at(item, "location", "displayLocation")),
        distance=short(at(item, "location", "mainDistance")),
        cancellation=short(at(block, "freeCancellationUntil")),
        meal=short(at(block, "mealPlanIncluded", "text")),
        charges=_charges(price),
    )


def room_state(root: Node) -> RoomState | None:
    for node in walk(root):
        if node.tag != "script" or node.attrs.get("data-capla-store-data") != "apollo":
            continue
        body = text_content(node)
        if len(body) > 2_000_000:
            continue
        try:
            queries = at(json.loads(body), "ROOT_QUERY", "searchQueries")
        except (ValueError, RecursionError):
            continue
        if not isinstance(queries, dict):
            continue
        searches = [v for k, v in queries.items() if k.startswith("search(")]
        if len(searches) != 1:
            continue
        try:
            search = _Search.model_validate(searches[0])
        except ValidationError:
            continue
        return RoomState(
            start=search.start,
            end=search.end,
            adults=search.adults,
            rooms=search.rooms,
            children=search.children,
            offers=tuple(row for item in islice(search.results, 100) if (row := _room(item))),
        )
    return None


class CardQuote(BaseModel):
    model_config = ConfigDict(frozen=True, str_max_length=300)
    room: str
    amount: Decimal
    occupancy: str
    cancel: bool
    meal: bool
    prepay: bool
    nonrefundable: bool
    missing_filters: bool
    sponsored: bool
    tax: str = "taxes/fees not stated"


class CardPlace(BaseModel):
    model_config = ConfigDict(frozen=True, str_max_length=300)
    name: str
    location: str
    distance: str
    score: str
    count: str
    quote: CardQuote | None = None
    unavailable: bool = False
    url: str = Field(default="", max_length=2000)


def place_key(url: str) -> str:
    """Same property, dates, adults, children and room count, ignoring tracking parameters."""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return ""
    if parsed.netloc != "www.booking.com" or parsed.scheme != "https":
        return ""
    q = parse_qs(parsed.query, keep_blank_values=True)
    keys = ("checkin", "checkout", "group_adults", "group_children", "no_rooms")
    if not all(len(q.get(k, [])) == 1 for k in keys) or not re.fullmatch(
        r"/hotel/[a-z]{2}/[\w-]+\.html", parsed.path
    ):
        return ""
    blocks = q.get("matching_block_id", [""])
    if len(blocks) != 1 or not re.fullmatch(r"[0-9_]{0,120}", blocks[0]):
        return ""
    return "|".join((parsed.path, *(q[k][0] for k in keys), blocks[0]))


def property_url(url: str) -> str:
    if not place_key(url):
        return ""
    # Keep the stay, room and selected filters. Booking also puts session IDs in card URLs.
    parsed = urlsplit(url)
    keys = {
        "checkin",
        "checkout",
        "group_adults",
        "group_children",
        "no_rooms",
        "selected_currency",
        "matching_block_id",
        "highlighted_blocks",
        "all_sr_blocks",
        "sr_pri_blocks",
        "nflt",
    }
    query = urlencode([(k, v) for k, v in parse_qsl(parsed.query) if k in keys])
    link = parsed._replace(query=query, fragment="").geturl()
    return link if len(link) <= 2000 else ""


def _card_quote(node: Node, key: str) -> CardQuote | None:
    fields: dict[str, list[Node]] = {}
    for el in walk(node):
        if tag := el.attrs.get("data-testid"):
            fields.setdefault(tag, []).append(el)
    keys = (
        "recommended-units",
        "price-and-discounted-price",
        "price-for-x-nights",
        "availability-cta-btn",
    )
    if not all(len(fields.get(k, [])) == 1 for k in keys):
        return None
    unit, price, occupancy, button = (fields[k][0] for k in keys)
    if place_key(button.attrs.get("href", "")) != key or not key.rpartition("|")[2]:
        return None
    labels = [short(text_content(n)) for n in walk(unit) if n.tag == "h4"]
    amount = dollars(text_content(price))
    body = text_content(node)
    if (
        len(labels) != 1
        or not labels[0]
        or amount is None
        or re.search(r"members-only|sign in for", body, re.I)
    ):
        return None
    terms = {n.text.strip().casefold() for n in walk(unit) if n.tag == "#text"}
    return CardQuote(
        room=labels[0],
        amount=amount,
        occupancy=short(re.sub(r"\s*,\s*", ", ", " ".join(text_content(occupancy).split()))),
        cancel="free cancellation" in terms,
        meal="breakfast included" in terms,
        prepay="no prepayment needed" in terms,
        nonrefundable="non-refundable" in terms,
        missing_filters="missing filters:" in body.casefold(),
        tax=stated_taxes(n.text for n in walk(node) if n.tag == "#text"),
        sponsored=any(n.text.strip() == "Ad" for n in walk(node)),
    )


def card_places(root: Node) -> dict[str, CardPlace]:
    places = {}
    for node in walk(root):
        if node.attrs.get("data-testid") != "property-card":
            continue
        parts = {
            e.attrs.get("data-testid"): e
            for e in walk(node)
            if e.attrs.get("data-testid")
            in {"title-link", "title", "address-link", "distance", "review-score"}
        }
        title = parts.get("title-link")
        if title is None or not (key := place_key(title.attrs.get("href", ""))):
            continue
        fields = {k: short(text_content(v).strip()) for k, v in parts.items()}
        score = re.search(
            r"Scored (\d+(?:\.\d+)?)\s+.*?([\d,]+) reviews?", fields.get("review-score", "")
        )
        places[key] = CardPlace(
            name=fields.get("title", ""),
            url=property_url(title.attrs["href"]),
            location=fields.get("address-link", ""),
            distance=fields.get("distance", ""),
            score=score[1] if score else "",
            count=score[2] if score else "",
            quote=_card_quote(node, key),
            unavailable=any(
                n.tag == "#text"
                and n.text.strip() == "This property is unavailable on our site for your dates"
                for n in walk(node)
            ),
        )
        if len(places) >= 100:
            break
    return places
