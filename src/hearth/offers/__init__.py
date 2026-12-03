"""Shared offers vocabulary, the adapter to the existing request contracts, and `register`,
the one function through which the core learns what the offer kinds add (hearth/registry.py)."""

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, get_args

from hearth.offers.availability_types import Kind as TravelKind
from hearth.offers.cars.contracts import Kind as CarKind
from hearth.tools.caller import arg, words
from hearth.tools.schema import lean_schema

if TYPE_CHECKING:
    from mcp.server.mcpserver.exceptions import ToolError
    from mcp.types import Tool
    from playwright.async_api import CDPSession, Page
    from starlette.responses import StreamingResponse

    from hearth.daemon.reply_protocol import Reply, ReplyCall
    from hearth.engine.snapshot.model import PageSnapshot
    from hearth.models import Document
    from hearth.registry import Registry, SessionReading

FAMILY_KINDS: dict[str, tuple[str, ...]] = {
    "availability": get_args(TravelKind),
    "cars": get_args(CarKind),
}
CAR_TOPICS: dict[str, tuple[str, ...]] = {
    "car_sale": (),
    "car_check": ("price", "history", "recalls", "specs", "reports"),
    "car_compare": (),
    "car_model": (
        "value",
        "depreciation",
        "cost",
        "problems",
        "recalls",
        "complaints",
        "investigations",
        "safety",
        "economy",
        "msrp",
        "incentives",
    ),
}
HOME_KINDS = ("home_rent", "home_sale", "home_check")
PRODUCT_KINDS = ("product",)
JOB_KINDS = ("job",)
PUBLIC_KINDS = {
    "availability": ("flight", "calendar", "hotel", "rental", "car_rental", "train"),
    "cars": tuple(CAR_TOPICS),
    "homes": HOME_KINDS,
    "products": PRODUCT_KINDS,
    "jobs": JOB_KINDS,
}
# Homes have no older tool of their own: the family exists only inside `offers`.
_FAMILY = {
    kind: family
    for family, kinds in FAMILY_KINDS.items()
    for kind in (*kinds, *PUBLIC_KINDS[family])
} | dict.fromkeys(HOME_KINDS, "homes")
_FAMILY |= dict.fromkeys(PRODUCT_KINDS, "products")  # Products, likewise.
_FAMILY |= dict.fromkeys(JOB_KINDS, "jobs")  # And job postings.
_MILLIMETRES_PER_MILE = 1_609_344
DESCRIPTION = (
    "Find, compare or check live priced offers behind search forms for flights, hotels, "
    "vacation homes, airport rental cars, one way London-Paris trains, US cars for sale, "
    "homes, one product's store prices and job postings. "
    "Use search and scrape for ordinary research."
)


def offer_family(name: str, arguments: dict[str, Any]) -> str | None:
    if name in FAMILY_KINDS:
        return name
    kind = arguments.get("kind")
    return _FAMILY.get(kind) if name == "offers" and isinstance(kind, str) else None


def offer_arguments(family: str, arguments: dict[str, Any]) -> dict[str, Any]:
    from mcp.server.mcpserver.exceptions import ToolError  # noqa: PLC0415 - daemon validation

    if family == "availability":
        if arguments.get("topic") is not None:
            raise ToolError(f"{arguments['kind']} accepts no topic.")
        if arguments.get("min_price") is not None:
            raise ToolError("min_price applies to cars for sale.")
        if arguments.get("kind") == "flight":
            # The SDK otherwise discards selectors shared by the all-kinds offers schema.
            from hearth.offers.availability.query import Lookup  # noqa: PLC0415

            if extra := next(
                (k for k, v in arguments.items() if v is not None and k not in Lookup.model_fields),
                None,
            ):
                raise ToolError(
                    f"Flight lookup does not accept {extra!r}. Flights have no airline filter. "
                    "Search the route and dates to see which airlines returned readable fares."
                )
        return {**arguments, "kind": "car"} if arguments.get("kind") == "car_rental" else arguments

    destination = arguments.get("destination")
    distance = arguments.get("distance_m")
    low, high = arguments.get("min_price"), arguments.get("max_price")
    if destination is not None and arguments.get("zip") is not None:
        raise ToolError(f"Use {arg('destination')} or {arg('zip')} once for the US ZIP code.")
    if (low is not None or high is not None) and arguments.get("price_usd") is not None:
        raise ToolError(
            f"Use {arg('min_price')} and {arg('max_price')} or the legacy {arg('price_usd')} range."
        )
    selectors = {
        name: value
        for name, value in arguments.items()
        if name not in {"destination", "distance_m", "min_price", "max_price"}
    }
    if destination is not None:
        selectors["zip"] = destination
    if distance is not None:
        if arguments.get("radius_mi") is not None:
            raise ToolError(
                words("Use distance_m or the legacy radius_mi once.", "Use --radius-mi for cars.")
            )
        if type(distance) is not int or distance * 1000 < _MILLIMETRES_PER_MILE:
            raise ToolError(
                words(
                    "Provide distance_m as a whole number of metres allowing one mile.",
                    "Use --radius-mi for cars.",
                )
            )
        selectors["radius_mi"] = distance * 1000 // _MILLIMETRES_PER_MILE
    if low is not None or high is not None:
        selectors["price_usd"] = (low, high)
    return selectors


def _compact(schema: dict[str, Any]) -> dict[str, Any]:
    """Use type unions for nullable values inside a pair and items for homogeneous pairs."""
    if (
        "anyOf" in schema
        and len(schema["anyOf"]) == 2
        and schema["anyOf"][1] == {"type": "null"}
        and isinstance(schema["anyOf"][0].get("type"), str)
    ):
        value = _compact(schema["anyOf"][0])
        if "enum" in value:
            value = {**value, "enum": [*value["enum"], None]}
        return {
            **{key: val for key, val in schema.items() if key != "anyOf"},
            **value,
            "type": [value["type"], "null"],
        }
    if (
        "prefixItems" in schema
        and schema.get("minItems") == schema.get("maxItems") == len(schema["prefixItems"]) == 2
        and schema["prefixItems"][0] == schema["prefixItems"][1]
    ):
        return {
            **{key: val for key, val in schema.items() if key != "prefixItems"},
            "items": _compact(schema["prefixItems"][0]),
        }
    return schema


def offer_tool(schemas: dict[str, dict[str, Any]]) -> "Tool":
    from mcp.types import Tool  # noqa: PLC0415 - catalog construction

    travel = lean_schema(schemas["availability"])["properties"]
    cars = lean_schema(schemas["cars"])["properties"]
    fields = {
        **travel,
        **{key: val for key, val in cars.items() if key not in {"zip", "price_usd", "topic"}},
        "kind": {
            "enum": [
                *PUBLIC_KINDS["availability"],
                *CAR_TOPICS,
                *HOME_KINDS,
                *PRODUCT_KINDS,
                *JOB_KINDS,
            ],
        },
        "destination": cars["zip"],
        "min_price": {"type": "integer"},
        "beds": {"type": ["integer", "array"]},
        "baths": {"type": "number"},
        "features": {"type": "array", "items": {"type": "string"}},
        "query": {"type": "string"},
        "employer": {"type": "string"},
        "sqft": {"type": "integer"},
    }
    props = {key: _compact(value) for key, value in fields.items()}
    # What a first call needs; a wrong call's reply has the rest: the car_check identity
    # rule, the car_compare count, distance_m for hotels only, what each topic covers.
    # Without "Travel needs destination and start." a car_rental call put the airport in
    # origin, and without "topic" a car_model call left it out (evals/tool-calls, 2026-11-30).
    props["kind"]["description"] = (
        "Travel needs destination and start. car_check checks one car; car_model needs make, "
        "model and topic; product needs model, or query for a kind of product; job needs query."
    )
    props["destination"]["description"] = (
        "City or airport; hotel: landmark, city also; car ZIP or City, ST; home: Area, City, ST; "
        "job: City, ST, state or remote."
    )
    props["end"]["description"] = "Calendar: at most 31 days from start."
    props["compare"]["description"] = "Hotel comparison needs property_name."
    props["limit"]["description"] = "At most 20."
    props["max_price"]["description"] = (
        "Travel fare/night/rental total (train GBP); car/home whole USD."
    )
    props["adults"]["description"] = "car_rental: seats."
    first, *rest = props["sort"]["enum"]
    props["sort"]["enum"] = [first, "site", *rest, "newest", "price_per_sqft", "pay"]
    props["beds"]["description"] = "n or [low, high]; 0 studio."
    props["baths"]["description"] = "At least."
    props["features"]["description"] = "Words each listing must show."
    props["topic"] = {
        "type": "string",
        "description": "car_check (omit for all): "
        + ", ".join(CAR_TOPICS["car_check"])
        + ". car_model: "
        + ", ".join(CAR_TOPICS["car_model"])
        + ". home_check: rent or sale.",
    }
    props["urls"]["description"] = "car_check, home_check: one listing; car_compare: 2-5."
    return Tool(
        name="offers",
        description=DESCRIPTION,
        input_schema={"type": "object", "properties": props, "required": ["kind"]},
    )


def problem_series(arguments: Mapping[str, Any]) -> bool:
    """The paced model-year series: problems, or a record topic over a year range."""
    topic, years = arguments.get("topic"), arguments.get("years")
    ranged = isinstance(years, (list, tuple)) and len(years) == 2 and years[0] != years[1]
    return topic == "problems" or (topic in {"complaints", "recalls", "investigations"} and ranged)


def _definition() -> "Tool":
    from hearth.daemon.offer_tools import definition  # noqa: PLC0415 - catalog construction

    return definition()


async def _dispatch(name: str, body: "ReplyCall") -> "Reply | StreamingResponse":
    from hearth.daemon.offer_tools import dispatch  # noqa: PLC0415 - tool execution only

    return await dispatch(name, body)


def _argument_error(name: str, body: "ReplyCall", error: "ToolError") -> "Reply | None":
    from hearth.daemon.offer_tools import argument_error  # noqa: PLC0415 - tool execution only

    return argument_error(name, body, error)


async def _wait_for_results(
    page: "Page", url: str, deadline: float, *, public: bool, readings: tuple["SessionReading", ...]
) -> None:
    from hearth.offers.availability.ready import wait_for_results  # noqa: PLC0415 - browser reads only

    await wait_for_results(page, url, deadline, public=public, readings=readings)


def _observe(session: "CDPSession | None", url: str) -> "SessionReading | None":
    from hearth.offers.availability.responses import OfferResponses  # noqa: PLC0415

    return OfferResponses.observe(session, url)


def _with_public_travel(document: "Document", snapshot: "PageSnapshot") -> "Document":
    from hearth.offers.availability.public_page import with_public_travel  # noqa: PLC0415

    return with_public_travel(document, snapshot)


def register() -> "Registry":
    """What the offer kinds add to the core; `hearth.registry.loaded()` calls it once.

    The tool and the page hooks import their modules when first used, so a command-line
    start pays only for the commands.
    """
    from hearth.offers.cli_offers import COMMANDS, GROUPS  # noqa: PLC0415
    from hearth.registry import CallFacts, PageHooks, RegisteredTool, Registry  # noqa: PLC0415

    offers = RegisteredTool(
        name="offers",
        calls={
            "offers": CallFacts(stop_on_disconnect=True, stats="scrape", long_read=problem_series),
            # The two older tools `offers` is built from, still called by older clients.
            "availability": CallFacts(stats="scrape"),
            "cars": CallFacts(stop_on_disconnect=True, long_read=problem_series),
        },
        definition=_definition,
        dispatch=_dispatch,
        argument_error=_argument_error,
    )
    hooks = PageHooks(
        before_snapshot=(_wait_for_results,),
        observe_session=(_observe,),
        rewrite=(_with_public_travel,),
    )
    return Registry(tools=(offers,), commands=COMMANDS, groups=GROUPS, hooks=hooks)
