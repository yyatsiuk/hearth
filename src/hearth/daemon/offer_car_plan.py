"""Map public offers kinds onto the unchanged car query contracts."""

import re
from dataclasses import dataclass
from typing import Annotated, Any

from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field, StrictStr, TypeAdapter

from hearth.offers.cars.contracts import LIMIT_CAP, CarQuery, Kind, Topic
from hearth.offers.cars.geo import nearest_zip
from hearth.offers.cars.marketplaces.addresses import central_zip
from hearth.offers.schema import CAR_TOPICS, offer_arguments
from hearth.tools.caller import arg, words

_VINS = TypeAdapter(Annotated[tuple[StrictStr, ...], Field(min_length=2, max_length=5)])
_MODEL_FACTS = {"recalls", "complaints", "investigations", "safety", "economy", "problems"}
# Official record sets that take one model year; a range reads the problem-years series.
_RANGE_RECORDS = {"complaints", "recalls", "investigations"}
_ONE_CAR = "car_check takes one listing URL or one VIN; use car_compare for two to five cars."


@dataclass(frozen=True)
class Part:
    name: str
    query: CarQuery
    vins: tuple[str, ...] = ()
    resolve_listing: bool = False
    summary_only: bool = False
    # A record topic asked over a year range: the problem-years table, these columns only.
    view: str | None = None


def _selectors(arguments: dict[str, Any]) -> dict[str, Any]:
    if arguments.get("distance_m") is not None:
        raise ToolError(
            words("distance_m is hotel-only. Use radius_mi for cars.", "Use --radius-mi for cars.")
        )
    chosen = {
        key: val
        for key, val in offer_arguments("cars", arguments).items()
        if key not in {"kind", "topic", "vins"} and val is not None
    }
    if type(limit := chosen.get("limit")) is int and limit > LIMIT_CAP:
        chosen["limit"] = LIMIT_CAP  # a larger request is capped, not refused (capped_note)
    if isinstance(zip_code := chosen.get("zip"), str) and "," in zip_code:
        if len(zip_code) > 80 or not (nearest := central_zip(zip_code) or nearest_zip(zip_code)):
            raise ToolError("City, ST could not be resolved. Use a five-digit ZIP.")
        chosen["zip"] = nearest
        slug = re.sub(r"[^a-z0-9]+", "-", zip_code.casefold()).strip("-")
        if re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*-[a-z]{2}", slug):
            chosen["place"] = slug
    return chosen


def capped_note(arguments: dict[str, Any], text: str) -> str:
    """Say on the header line that a larger limit was capped."""
    limit = arguments.get("limit")
    if type(limit) is not int or limit <= LIMIT_CAP or not text:
        return text
    first, newline, rest = text.partition("\n")
    return f"{first} · {arg('limit')} capped at {LIMIT_CAP}{newline}{rest}"


def _compare(chosen: dict[str, Any], vins: Any) -> Part:
    urls = chosen.get("urls")
    if chosen.get("vin") is not None or (urls is None) == (vins is None):
        raise ToolError(
            words(
                "car_compare requires 2 to 5 listing URLs or 2 to 5 VINs.",
                "For hearth offers car_compare, repeat --url or --vin two to five times.",
            )
        )
    members = _VINS.validate_python(vins) if vins is not None else ()
    if members:
        chosen = {**chosen, "vin": members[0]}
    return Part("Comparison", CarQuery.model_validate({**chosen, "kind": "compare"}), members)


def _check(chosen: dict[str, Any], topic: Any) -> tuple[Part, ...]:
    if "vin" not in chosen and "urls" not in chosen:
        return _attributes(chosen, topic)
    if ("vin" in chosen) == ("urls" in chosen):
        raise ToolError(words(_ONE_CAR, "For two to five cars use hearth offers car_compare."))
    identity = CarQuery.model_validate({**chosen, "kind": "history"})
    if identity.urls and len(identity.urls) != 1:
        raise ToolError(words(_ONE_CAR, "For two to five cars use hearth offers car_compare."))
    if topic == "history":
        return (Part("History", identity),)
    if topic == "reports":
        return (Part("Reports", CarQuery(kind="history", topic="reports")),)
    price = Part("Price", CarQuery.model_validate({**chosen, "kind": "value", "topic": "fair"}))
    if topic == "price":
        return (price,)
    if topic is None:
        return price, Part("History", identity)
    facts: tuple[tuple[str, Topic], ...] = (
        (("Recalls", "recalls"),)
        if topic == "recalls"
        else (("Identity", "decode"), ("Safety", "safety"), ("Economy", "economy"))
    )
    parts = tuple(
        Part(
            name,
            CarQuery.model_validate({**chosen, "kind": "facts", "topic": record}),
            resolve_listing=bool(identity.urls),
        )
        for name, record in facts
    )
    return parts


def _attributes(chosen: dict[str, Any], topic: Any) -> tuple[Part, ...]:
    year, mileage, ask = (chosen.get(field) for field in ("years", "miles", "price_usd"))
    if (
        not (chosen.get("make") and chosen.get("model"))
        or not _single(year)
        or not _single(mileage)
        or not isinstance(ask, tuple)
        or ask[1] is None
        or ask[0] not in (None, ask[1])
    ):
        raise ToolError(
            words(
                "Use one listing, a VIN, or make/model, one year, mileage and max_price.",
                "Use --url or --vin, or supply --make, --model, --years, --miles and --max-price.",
            )
        )
    scoped = {**chosen, "price_usd": (ask[1], ask[1])}
    if topic in (None, "price"):
        price = Part("Price", CarQuery.model_validate({**scoped, "kind": "value", "topic": "fair"}))
        history = Part("History", CarQuery.model_validate({**scoped, "kind": "history"}))
        return (price, history) if topic is None else (price,)
    if topic == "history":
        return (Part("History", CarQuery.model_validate({**scoped, "kind": "history"})),)
    if topic == "recalls":
        return (
            Part("Recalls", CarQuery.model_validate({**scoped, "kind": "facts", "topic": topic})),
        )
    if topic == "reports":
        return (Part("Reports", CarQuery(kind="history", topic="reports")),)
    raise ToolError("Use a listing or VIN for exact-car specs.")


def _single(bounds: Any) -> bool:
    return (
        isinstance(bounds, (tuple, list))
        and len(bounds) == 2
        and bounds[0] is not None
        and bounds[0] == bounds[1]
    )


def plan(arguments: dict[str, Any]) -> tuple[Part, ...]:
    """Build the bounded operations for a public offers call."""
    kind = arguments["kind"]
    topic = arguments.get("topic")
    topics = CAR_TOPICS[kind]
    if (topic is not None and topic not in topics) or (topic is None and kind == "car_model"):
        choices = ", ".join(topics)
        raise ToolError(f"{kind} topics: {choices}." if choices else f"{kind} accepts no topic.")
    chosen = _selectors(arguments)
    if kind == "car_sale":
        if chosen.get("vin") or arguments.get("vins") is not None:
            raise ToolError(
                words(
                    "Use car_check or car_compare to select vehicles by VIN.",
                    "Use hearth offers car_check or hearth offers car_compare with --vin.",
                )
            )
        chosen.setdefault("limit", 10)
        return (Part("Listings", CarQuery.model_validate({**chosen, "kind": "listings"})),)
    if kind == "car_compare":
        return (_compare(chosen, arguments.get("vins")),)
    if kind == "car_check":
        if arguments.get("vins") is not None:
            raise ToolError(words(_ONE_CAR, "For two to five cars use hearth offers car_compare."))
        return _check(chosen, topic)
    if not chosen.get("make") or not chosen.get("model"):
        raise ToolError(f"car_model requires {arg('make')} and {arg('model')}.")
    if chosen.get("vin") or arguments.get("vins") is not None:
        raise ToolError(
            words("Use car_check for an individual VIN.", "Use hearth offers car_check --vin VIN.")
        )
    if topic == "value":
        guide = CarQuery.model_validate({**chosen, "kind": "value", "topic": "guide"})
        # The median is the car_sale sample for the same selectors, summed up in one line.
        sample = CarQuery.model_validate({"limit": 10, **chosen, "kind": "listings"})
        return (Part("Guide value", guide), Part("Median asking price", sample, summary_only=True))
    if topic in _RANGE_RECORDS and (years := chosen.get("years")) and not _single(years):
        series = CarQuery.model_validate({**chosen, "kind": "facts", "topic": "problems"})
        return (Part("Model", series, view=topic),)
    family: Kind = "facts" if topic in _MODEL_FACTS else "value"
    internal = "ownership_cost" if topic == "cost" else topic
    return (Part("Model", CarQuery.model_validate({**chosen, "kind": family, "topic": internal})),)
