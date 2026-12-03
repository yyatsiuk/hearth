"""Bind a public booking link to the property and city identified by the publisher."""

from __future__ import annotations

import json
import re
import unicodedata
from contextvars import ContextVar
from typing import TYPE_CHECKING
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from hearth.offers.availability.dom import text_content, walk
from hearth.offers.availability.google import visible
from hearth.offers.availability.places import matches_address

if TYPE_CHECKING:
    from hearth.engine.snapshot.model import Node
    from hearth.offers.availability.query import Lookup

# Only the page explicitly requested by a hotel comparison receives the hotel projection.
requested_hotel: ContextVar[tuple[str, Lookup] | None] = ContextVar("requested_hotel", default=None)
_BOOK = re.compile(
    r"(?:book(?: now| a room| your stay)?|reservations?|reserve(?: now)?|check availability)"
    r"(?: \(opens in new window\))?",
    re.I,
)


def words(s: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", s).casefold()))


def property_words(trip: Lookup) -> str:
    name, city = words(trip.property_name or ""), words(trip.stay_place.city)
    return name.removesuffix(f" {city}").removeprefix(f"{city} ") or name


def named(name: str, trip: Lookup) -> bool:
    wanted, city = property_words(trip), words(trip.stay_place.city)
    return bool(wanted) and words(name) in {wanted, f"{wanted} {city}", f"{city} {wanted}"}


def public_link(url: str) -> bool:
    try:
        u = urlsplit(url)
        return bool(
            u.scheme == "https"
            and u.hostname
            and not u.username
            and not u.password
            and u.port in (None, 443)
            and not re.search(
                r"(?:^|/)(?:login|sign-in|checkout|payment|account)(?:/|$)", u.path, re.I
            )
        )
    except ValueError:
        return False


def dated_engine(link: str, trip: Lookup) -> str | None:
    if not public_link(link):
        return None
    u = urlsplit(link)
    if u.hostname == "direct-book.com" and re.fullmatch(r"/properties/[a-zA-Z0-9_-]+/?", u.path):
        if any(
            k not in {"locale", "currency"} and not k.startswith("utm_")
            for k, _ in parse_qsl(u.query, keep_blank_values=True)
        ):
            return None
        args = {
            "checkInDate": str(trip.start),
            "checkOutDate": str(trip.end),
            "items[0][adults]": str(trip.adults),
            "items[0][children]": "0",
            "items[0][infants]": "0",
            "currency": "USD",
        }
    elif u.path in ("", "/"):
        # SynXis also serves hotel-branded hosts. Never forward tracking or restricted-rate codes.
        params = [
            (k.lower(), v)
            for k, v in parse_qsl(u.query, keep_blank_values=True)
            if not k.startswith(("_", "utm_"))
        ]
        args = dict(params)
        if (
            len(args) != len(params)
            or not re.fullmatch(r"[1-9]\d{0,9}", args.get("hotel", ""))
            or set(args)
            - {
                "hotel",
                "chain",
                "config",
                "theme",
                "level",
                "locale",
                "currency",
                "productcurrency",
            }
            or any(not re.fullmatch(r"[a-zA-Z0-9_.-]{1,80}", v) for v in args.values())
        ):
            return None
        args.update(
            arrive=str(trip.start),
            depart=str(trip.end),
            adult=str(trip.adults),
            child="0",
            rooms="1",
            currency="USD",
        )
        if "productcurrency" in args:
            args["productcurrency"] = "USD"
    else:
        return None
    return urlunsplit(("https", u.netloc, u.path or "/", urlencode(args), ""))


def _canonical(url: str) -> tuple[str, str]:
    u = urlsplit(url)
    return u.netloc.lower().removeprefix("www."), u.path.rstrip("/")


def _hotel_entities(raw: str) -> list[dict[str, object]]:
    if len(raw) > 256_000:
        return []
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return []
    entries = data if isinstance(data, list) else [data]
    result = []
    for entry in entries:
        if isinstance(entry, dict):
            graph = entry.get("@graph")
            for h in (entry, *(graph[:200] if isinstance(graph, list) else [])):
                if isinstance(h, dict) and h.get("@type") in (
                    "Hotel",
                    "Resort",
                    "LodgingBusiness",
                    "BedAndBreakfast",
                ):
                    result.append(h)
    return result


def publisher_match(url: str, name: str) -> bool:
    # A reseller's property listing can also carry Hotel JSON-LD. Require a branded host.
    parts = _canonical(url)[0].split(".")
    if len(parts) != 2 and not (len(parts) == 3 and len(parts[-1]) == 2 and len(parts[-2]) <= 3):
        return False
    tokens = words(name).removeprefix("the ").split()
    brand = "".join(tokens)
    domain = parts[0].replace("-", "")
    # Chain sites may publish several named hotels under the chain's own domain.
    return (len(brand) >= 3 and brand in domain) or (
        len(domain) >= 4
        and domain in tokens
        and domain not in {"hotel", "resort", "inns", "hotels"}
    )


def official_booking(root: Node, url: str, trip: Lookup) -> str:
    if not publisher_match(url, property_words(trip)):
        return ""
    nodes = tuple(walk(root))
    entities = [
        h
        for n in nodes
        if n.tag == "script" and n.attrs.get("type") == "application/ld+json"
        for h in _hotel_entities(text_content(n))
    ]
    if not any(
        isinstance(name := h.get("name"), str)
        and named(name, trip)
        and isinstance(address := h.get("address"), dict)
        and matches_address(trip.stay_place, address)
        and isinstance(home := h.get("url"), str)
        and public_link(home)
        and _canonical(home) == _canonical(url)
        for h in entities
    ):
        return ""
    targets = set()
    for n in nodes:
        if n.tag != "a" or not n.attrs.get("href") or not visible(n):
            continue
        labels = (text_content(n), n.attrs.get("aria-label", ""))
        if not any(_BOOK.fullmatch(" ".join(label.split())) for label in labels):
            continue
        try:
            href = urljoin(url, n.attrs["href"])
        except ValueError:
            continue
        if target := dated_engine(href, trip):
            targets.add(target)
    return targets.pop() if len(targets) == 1 else ""
