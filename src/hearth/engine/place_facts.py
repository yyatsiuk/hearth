"""A business or place page's own facts, written ahead of its ordinary reading.

Local pages put the facts a visitor asks for (address, phone, the week's hours, holiday
hours, rating) into schema.org data, while the visible page draws them in widgets that a
question's passage selection skipped: the San Jose library's weekly hours and phone came
back only on a second, full read (2026-11-26). The facts are the page's own data, shown
as stated: nothing is computed, and a rating is never derived from reviews.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from hearth.engine.place_hours import regular_hours, special_hours
from hearth.engine.place_types import PLACE_TYPES
from hearth.engine.product_data import Item, elements, micro_item, objects, scalar
from hearth.engine.products import literal
from hearth.engine.snapshot import PageSnapshot, text_content
from hearth.engine.structured_data import ld_documents, ld_items, schema_types

# A page that calls itself an article is about its story, not about the business that
# published it (a plumber's blog post carries the plumber's LocalBusiness).
_EDITORIAL = frozenset(
    {
        "Article",
        "NewsArticle",
        "BlogPosting",
        "LiveBlogPosting",
        "Report",
        "ScholarlyArticle",
        "TechArticle",
        "OpinionNewsArticle",
        "AnalysisNewsArticle",
        "ReviewNewsArticle",
    }
)
_MAX_PLACES = 5
_MAX_DEPARTMENTS = 5
_FACT_FIELDS = ("Address", "Phone", "Hours", "Special hours")


@dataclass(frozen=True, slots=True)
class PlaceReading:
    prefix: str
    source: str


@dataclass(frozen=True, slots=True)
class _Data:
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


def _data(snapshot: PageSnapshot) -> _Data:
    nodes = tuple(elements(snapshot.root))
    scripts = [
        text_content(n)
        for n in nodes
        if n.tag == "script"
        and n.attrs.get("type", "").lower().split(";")[0] == "application/ld+json"
    ]
    items = [item for document in ld_documents(scripts) for item in ld_items(document)]
    scopes = [n for n in nodes if "itemscope" in n.attrs and not n.attrs.get("itemprop")]
    scoped = [schema_types(n.attrs.get("itemtype", "").split()) for n in scopes]
    types = {t for item in items for t in schema_types(item.get("@type"))}.union(*scoped)
    graph = {key: i for i in items if isinstance(key := i.get("@id"), str) and len(i) > 1}
    places = [("JSON-LD", i) for i in items if schema_types(i.get("@type")) & PLACE_TYPES]
    places += [
        ("microdata", micro_item(n))
        for n, kinds in zip(scopes, scoped, strict=True)
        if kinds & PLACE_TYPES
    ]
    return _Data(tuple(places), graph, bool(types & _EDITORIAL))


def _kind(item: Item) -> str:
    kinds = [k for k in _declared(item.get("@type")) if k in PLACE_TYPES]
    specific = [k for k in kinds if k != "LocalBusiness"]
    return (specific or kinds or ["LocalBusiness"])[0]


def _declared(value: object) -> list[str]:
    values = value if isinstance(value, list) else [value]
    names = (v.rsplit("/", 1)[-1].rsplit(":", 1)[-1] for v in values if isinstance(v, str))
    return list(dict.fromkeys(name for value in names for name in value.split()))


def _address(value: object, data: _Data) -> str:
    if isinstance(value, list):
        value = next(iter(objects(value)), value[0] if value else "")
    if isinstance(value, str) and value not in data.graph:
        lines = (" ".join(line.split()) for line in value.splitlines())
        return ", ".join(line for line in lines if line) if "://" not in value else ""
    address = data.resolve(value)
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


def _phone(item: Item, data: _Data) -> str:
    stated = scalar(item.get("telephone"))
    points = (data.resolve(p) for p in objects(item.get("contactPoint")))
    return stated or next((t for p in points if (t := scalar(p.get("telephone")))), "")


def _rating(rating: Item) -> str:
    value = scalar(rating.get("ratingValue"))
    if not value:
        return ""
    if scale := scalar(rating.get("bestRating")):
        value = f"{value} out of {scale}"
    counts = (
        f"{n} {label}"
        for key, label in (("reviewCount", "reviews"), ("ratingCount", "ratings"))
        if (n := scalar(rating.get(key)))
    )
    return " · ".join((value, *counts))


def _coordinate(value: object) -> str:
    text = scalar(value)
    try:
        number = float(text)
    except ValueError:
        return ""
    # Floating noise in the page's own number ("-121.88525579999998") says nothing more.
    return f"{number:.7f}".rstrip("0").rstrip(".")


def _geo(geo: Item) -> str:
    latitude, longitude = _coordinate(geo.get("latitude")), _coordinate(geo.get("longitude"))
    return f"{latitude}, {longitude}" if latitude and longitude else ""


def _fields(item: Item, data: _Data) -> list[tuple[str, str]]:
    values = (
        ("Address", _address(item.get("address"), data)),
        ("Phone", _phone(item, data)),
        ("Hours", regular_hours(item, data.resolve)),
        ("Special hours", special_hours(item, data.resolve)),
        ("Rating", _rating(data.resolve(item.get("aggregateRating")))),
        ("Price range", scalar(item.get("priceRange"))),
        ("Coordinates", _geo(data.resolve(item.get("geo")))),
    )
    return [(k, v) for k, v in values if v]


def _departments(item: Item, data: _Data) -> list[str]:
    lines = []
    for entry in objects(item.get("department")):
        part = data.resolve(entry)
        name = scalar(part.get("name"))
        facts = [f for f in (_phone(part, data), regular_hours(part, data.resolve)) if f]
        if name and facts:
            lines.append(f"- **{literal(name)}** {literal(' · '.join(facts))}")
    more = len(lines) - _MAX_DEPARTMENTS
    return lines[:_MAX_DEPARTMENTS] + ([f"- {more} more departments."] if more > 0 else [])


def _block(item: Item, data: _Data, read_on: str) -> list[str]:
    name = scalar(item.get("name"))
    lines = [f"**Place** {literal(name)} ({_kind(item)})" if name else f"**Place** {_kind(item)}"]
    fields = _fields(item, data)
    for key, value in fields:
        lines.append(f"- **{key}** {literal(value)}")
        if read_on and key in {"Hours", "Special hours"} and key == _last_hours(fields):
            lines.append(f"- **Read on** {read_on}")
    return lines + _departments(item, data)


def _last_hours(fields: Sequence[tuple[str, str]]) -> str:
    return next((k for k, _ in reversed(fields) if k in {"Hours", "Special hours"}), "")


def _read_on(snapshot: PageSnapshot) -> str:
    # The capture's own time, a field of the page value: the reader never reads the clock.
    captured = snapshot.captured_at
    moment: datetime = captured.astimezone(UTC) if captured.tzinfo else captured
    return moment.strftime("%A, %Y-%m-%d") + " (UTC)"


def _places(data: _Data) -> list[tuple[str, Item]]:
    seen: set[tuple[str, ...]] = set()
    chosen = []
    for source, item in data.places:
        fields = dict(_fields(item, data))
        if not any(fields.get(k) for k in _FACT_FIELDS):
            continue  # a bare name says nothing a visitor can use
        key = (scalar(item.get("name")).casefold(), fields.get("Address", ""))
        if key not in seen:
            seen.add(key)
            chosen.append((source, item))
    return chosen


def place_reading(snapshot: PageSnapshot) -> PlaceReading | None:
    data = _data(snapshot)
    if data.editorial or not data.places:
        return None
    places = _places(data)
    if not places:
        return None
    read_on = _read_on(snapshot)
    blocks: list[str] = []
    for _, item in places[:_MAX_PLACES]:
        lines = _block(item, data, read_on)
        if any(line.startswith("- **Read on**") for line in lines):
            read_on = ""  # said once, under the first hours shown
        blocks.append("\n".join(lines))
    if len(places) > _MAX_PLACES:
        blocks.append(f"*{len(places)} places on this page; the first {_MAX_PLACES} are shown.*")
    source = " and ".join(dict.fromkeys(s for s, _ in places))
    closing = f"*Place facts from this page's own structured data ({source}).*"
    return PlaceReading("\n\n".join(blocks) + "\n\n" + closing, source)
