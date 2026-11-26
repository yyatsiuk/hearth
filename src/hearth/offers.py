"""Shared offers vocabulary and the adapter to the existing request contracts."""

from typing import TYPE_CHECKING, Any, get_args

from hearth.availability_types import Kind as TravelKind
from hearth.cars.contracts import Kind as CarKind
from hearth.tool_schema import lean_schema

if TYPE_CHECKING:
    from mcp.types import Tool

FAMILY_KINDS: dict[str, tuple[str, ...]] = {
    "availability": get_args(TravelKind),
    "cars": get_args(CarKind),
}
_FAMILY = {kind: family for family, kinds in FAMILY_KINDS.items() for kind in kinds}
_MILLIMETRES_PER_MILE = 1_609_344
DESCRIPTION = (
    "Find, compare or check live priced offers behind search forms for flights, hotels, "
    "vacation homes, airport rental cars, one way London-Paris trains and US cars for sale. "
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
        if arguments.get("min_price") is not None:
            raise ToolError("min_price applies to cars for sale.")
        return arguments

    destination = arguments.get("destination")
    distance = arguments.get("distance_m")
    low, high = arguments.get("min_price"), arguments.get("max_price")
    if destination is not None and arguments.get("zip") is not None:
        raise ToolError("Use destination or zip once for the US ZIP code.")
    if (low is not None or high is not None) and arguments.get("price_usd") is not None:
        raise ToolError("Use min_price and max_price or the legacy price_usd range.")
    selectors = {
        name: value
        for name, value in arguments.items()
        if name not in {"destination", "distance_m", "min_price", "max_price"}
    }
    if destination is not None:
        selectors["zip"] = destination
    if distance is not None:
        if arguments.get("radius_mi") is not None:
            raise ToolError("Use distance_m or the legacy radius_mi once.")
        if type(distance) is not int or distance * 1000 < _MILLIMETRES_PER_MILE:
            raise ToolError("Provide distance_m as a whole number of metres allowing one mile.")
        selectors["radius_mi"] = distance * 1000 // _MILLIMETRES_PER_MILE
    if low is not None or high is not None:
        selectors["price_usd"] = (low, high)
    return selectors


def _compact(schema: dict[str, Any]) -> dict[str, Any]:
    """Use type unions for nullable fields and items for homogeneous pairs."""
    if (
        "anyOf" in schema
        and len(schema["anyOf"]) == 2
        and schema["anyOf"][1] == {"type": "null"}
        and isinstance(schema["anyOf"][0].get("type"), str)
    ):
        value = schema["anyOf"][0]
        value = _compact(value)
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
        **{key: val for key, val in cars.items() if key not in {"zip", "radius_mi", "price_usd"}},
        "kind": {"type": "string", "enum": list(_FAMILY)},
        "destination": cars["zip"],
        "min_price": {"type": ["integer", "null"]},
    }
    props = {key: _compact(value) for key, value in fields.items()}
    props["kind"]["description"] = (
        "Travel requires destination and start; calendar max 31 days; "
        "compare adds a source (hotel: property_name)."
    )
    props["destination"]["description"] = "City or airport for travel; five-digit US ZIP for cars."
    props["distance_m"]["description"] = "Metres; cars round down to miles."
    props["max_price"]["description"] = (
        "Travel fare/night/rental total (GBP train, else USD); whole USD for car sales."
    )
    props["adults"]["description"] = "Flight and train: 1; rental car: seats."
    props["max_stops"]["description"] = "0=nonstop"
    props["sort"]["enum"].insert(1, "site")
    props["sort"]["description"] = (
        "Travel: price or site. Car sales: price, mileage, year or distance."
    )
    return Tool(
        name="offers",
        description=DESCRIPTION,
        input_schema={"type": "object", "properties": props, "required": ["kind"]},
    )
