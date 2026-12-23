"""The fields of one place in a page's own schema.org data, each as the data states it."""

import re
from collections.abc import Mapping
from dataclasses import dataclass

from hearth.engine.extract.place.types import PLACE_TYPES
from hearth.engine.extract.product.data import Item, objects, scalar

# Words that name a kind of thing, not a place: a microdata scope with no name of its own
# read as "**Place** Store" on costco.com's older warehouse page (2026-11-26).
_TYPE_WORDS = frozenset(t.casefold() for t in (*PLACE_TYPES, "Place", "Organization", "Thing"))
_DIGITS = re.compile(r"\d")
_REVIEW_SITES = re.compile(
    r"^(?:yelp|google|angi|angie'?s list|facebook|tripadvisor|bbb|homeadvisor|birdeye|"
    r"trustpilot|houzz|thumbtack|nextdoor|opentable|zocdoc|healthgrades|foursquare)$",
    re.I,
)
_MAX_SOURCES = 6
# A location can be a Place whose address is a reference: enough steps for that, and an end
# for places that name each other.
_MAX_HOPS = 4


@dataclass(frozen=True, slots=True)
class Data:
    places: tuple[tuple[str, Item], ...]
    graph: Mapping[str, Item]
    editorial: bool

    def resolve(self, value: object) -> Item:
        if isinstance(value, str) and value in self.graph:
            return self.graph[value]  # an address given as a reference by URL (costco.com)
        if not isinstance(value, dict):
            return {}
        reference = value.get("@id")
        if isinstance(reference, str) and reference in self.graph:
            return {**self.graph[reference], **value}
        return value


def real_name(item: Item) -> str:
    name = scalar(item.get("name"))
    return "" if name.replace(" ", "").casefold() in _TYPE_WORDS else name


def kind(item: Item) -> str:
    values = item.get("@type")
    listed = values if isinstance(values, list) else [values]
    names = (v.rsplit("/", 1)[-1].rsplit(":", 1)[-1] for v in listed if isinstance(v, str))
    kinds = [n for value in names for n in value.split() if n in PLACE_TYPES]
    specific = [k for k in kinds if k != "LocalBusiness"]
    return (specific or kinds or ["LocalBusiness"])[0]


def _postal(value: object, data: Data, hops: int = _MAX_HOPS) -> str:
    if isinstance(value, list):
        value = next(iter(objects(value)), value[0] if value else "")
    if isinstance(value, str) and value not in data.graph:
        lines = (" ".join(line.split()) for line in value.splitlines())
        return ", ".join(line for line in lines if line) if "://" not in value else ""
    address = data.resolve(value)
    if "streetAddress" not in address and isinstance(address.get("address"), (dict, str)):
        # A Place given as the location; one that refers back to itself states no address.
        return _postal(address["address"], data, hops - 1) if hops else ""
    country = address.get("addressCountry")
    region = " ".join(
        filter(None, (scalar(address.get("addressRegion")), scalar(address.get("postalCode"))))
    )
    parts = (
        scalar(address.get("streetAddress")),
        scalar(address.get("addressLocality")),
        region,
        scalar(country.get("name") if isinstance(country, dict) else country),
    )
    return ", ".join(p for p in parts if p)


def address(item: Item, data: Data) -> str:
    """The address, or the location's when the address field is empty (costco.com)."""
    return _postal(item.get("address"), data) or _postal(item.get("location"), data)


def _one_number(value: object) -> str:
    """A phone, or "" for a list of different numbers that are not this place's one."""
    listed = value if isinstance(value, list) else [value]
    numbers = {"".join(_DIGITS.findall(scalar(v)))[-10:]: scalar(v) for v in listed if scalar(v)}
    return next(iter(numbers.values())) if len(numbers) == 1 else ""


def phone(item: Item, data: Data) -> str:
    location = data.resolve(item.get("location"))
    points = (data.resolve(p) for p in objects(item.get("contactPoint")))
    return (
        _one_number(item.get("telephone"))
        or _one_number(location.get("telephone"))
        or next((t for p in points if (t := _one_number(p.get("telephone")))), "")
    )


def _source(rating: Item, data: Data) -> str:
    for key in ("author", "publisher", "provider"):
        named = data.resolve(rating.get(key)) if isinstance(rating.get(key), dict) else {}
        if name := scalar(named.get("name")) or scalar(rating.get(key)):
            return name
    return ""


def rating(item: Item, data: Data, *, per_site_text: bool) -> str:
    """The aggregate rating as the data states it, with its source when the data names one.

    Expertise.com's data said 4.91 from 260 reviews while its text showed only Yelp,
    Google and Angi figures (2026-11-26); an aggregate with no named source is left out
    when the page's text gives per-site figures.
    """
    stated = data.resolve(item.get("aggregateRating"))
    value = scalar(stated.get("ratingValue"))
    source = _source(stated, data)
    if not value or (per_site_text and not source):
        return ""
    if scale := scalar(stated.get("bestRating")):
        value = f"{value} out of {scale}"
    counts = [
        f"{n} {label}"
        for key, label in (("reviewCount", "reviews"), ("ratingCount", "ratings"))
        if (n := scalar(stated.get(key)))
    ]
    origin = f"{source}, from the page's own data" if source else "from the page's own data"
    return " · ".join((value, *counts)) + f" ({origin})"


def ratings_by_source(item: Item, data: Data) -> str:
    """Per-site ratings the data attributes to a review site, never to a person."""
    found: dict[str, str] = {}
    for entry in objects(item.get("review")):
        review = data.resolve(entry)
        author = data.resolve(review.get("author"))
        name = scalar(author.get("name"))
        site = "Organization" in str(author.get("@type")) or _REVIEW_SITES.match(name)
        value = scalar(data.resolve(review.get("reviewRating")).get("ratingValue"))
        if name and value and site:
            found.setdefault(name, value)
    shown = " · ".join(f"{k} {v}" for k, v in list(found.items())[:_MAX_SOURCES])
    return f"{shown} (from the page's own data)" if shown else ""


def _coordinate(value: object) -> str:
    text = scalar(value)
    try:
        number = float(text)
    except ValueError:
        return ""
    # Floating noise in the page's own number ("-121.88525579999998") says nothing more.
    return f"{number:.7f}".rstrip("0").rstrip(".")


def geo(item: Item, data: Data) -> str:
    stated = data.resolve(item.get("geo"))
    latitude, longitude = _coordinate(stated.get("latitude")), _coordinate(stated.get("longitude"))
    return f"{latitude}, {longitude}" if latitude and longitude else ""
