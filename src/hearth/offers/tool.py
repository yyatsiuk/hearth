"""The `offers` tool: its definition, its dispatch by family and its argument errors.

`availability` and `cars` are the two older tools whose schemas `offers` is built from.
They are listed in no tool set; an older client still calls them by name.
"""

import asyncio
from datetime import date

from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
from mcp.server.mcpserver.tools.tool_manager import ToolManager
from mcp.types import Tool
from pydantic import StrictInt, StrictStr, ValidationError
from starlette.responses import StreamingResponse

from hearth.daemon.tool_support import current
from hearth.offers.availability.types import CarClassInput, Kind, Order
from hearth.offers.cars.contracts import (
    CarQuery,
    ListingSort,
    Market,
    SaleState,
    Topic,
    report_json,
)
from hearth.offers.cars.contracts import Kind as CarKind
from hearth.offers.schema import CAR_TOPICS, offer_arguments, offer_family, offer_tool
from hearth.tools.registration import READS, ToolResult
from hearth.tools.reply import Reply, ReplyCall

_family = ToolManager()


async def availability(  # noqa: PLR0913, PLR0917 - public lookup options
    kind: Kind,
    destination: str,
    start: date,
    end: date | None = None,
    origin: str | None = None,
    adults: int = 1,
    compare: bool = False,
    sort: Order = "price",
    limit: int = 5,
    max_stops: int | None = None,
    max_price: float | None = None,
    free_cancellation: bool = False,
    min_rating: float | None = None,
    breakfast: bool = False,
    property_name: str | None = None,
    distance_m: int | None = None,
    pickup_hour: int = 12,
    dropoff_hour: int = 12,
    car_class: CarClassInput | None = None,
) -> Reply:
    values = locals()
    from hearth.offers.availability import Lookup, read_lookup, render_lookup  # noqa: PLC0415

    call = current.get()
    try:
        trip = Lookup.model_validate(values)
    except ValidationError as error:
        from hearth.offers.availability.arguments import argument_error  # noqa: PLC0415

        return Reply(text=argument_error(error, call.body.source), failed=True)
    if trip.unsupported:
        return Reply(text=trip.unsupported)
    pages = await read_lookup(call, trip, call.body.source)
    text = await asyncio.to_thread(render_lookup, trip, *pages)
    return Reply(text=text, failed=not any(d and d.ok for d in pages))


async def cars(  # noqa: PLR0913, PLR0917 - public car query selectors
    kind: CarKind,
    make: StrictStr | None = None,
    model: StrictStr | None = None,
    trim: StrictStr | None = None,
    years: tuple[StrictInt | None, StrictInt | None] | None = None,
    price_usd: tuple[StrictInt | None, StrictInt | None] | None = None,
    miles: tuple[StrictInt | None, StrictInt | None] | None = None,
    zip: StrictStr | None = None,
    radius_mi: StrictInt | None = None,
    market: Market | None = None,
    state: SaleState | None = None,
    vin: StrictStr | None = None,
    vins: tuple[StrictStr, ...] | None = None,
    sort: ListingSort | None = None,
    urls: tuple[StrictStr, ...] | None = None,
    topic: Topic | None = None,
    limit: StrictInt | None = None,
) -> Reply:
    arguments = locals().copy()
    arguments.pop("vins")
    if limit is None:
        arguments["limit"] = 10 if kind == "listings" else 5
    from hearth.offers.cars.contracts import CarArgumentError  # noqa: PLC0415
    from hearth.offers.cars.reader import PublicReader, argument_error  # noqa: PLC0415
    from hearth.offers.cars.registry import require_providers  # noqa: PLC0415
    from hearth.offers.cars.render import render  # noqa: PLC0415
    from hearth.offers.cars.service import research  # noqa: PLC0415

    call = current.get()
    try:
        if vins is not None:
            if kind != "compare" or urls or vin or not 2 <= len(vins) <= 5:
                raise CarArgumentError("Compare accepts 2 to 5 VINs or URLs.")
            arguments["vin"] = vins[0]
        query = CarQuery.model_validate(arguments)
        from hearth.daemon.offer_history import history_web  # noqa: PLC0415
        from hearth.daemon.offer_model import model_reply, model_topic  # noqa: PLC0415
        from hearth.daemon.offer_reads import PublicReads  # noqa: PLC0415

        families = require_providers()
        engine = call.reads.service.engine
        if model_topic(query, legacy=True):
            return await model_reply(
                query, engine, families, json_output=call.body.json_output, legacy=True
            )
        pool = PublicReads()
        read = pool.wrap(PublicReader(engine, query, families=families))
        web = history_web(call, pool) if query.kind == "history" and query.topic is None else None
        report = await research(
            query, read, families=families, vin_selectors=vins or (), history_web=web
        )
    except ValidationError as error:
        return Reply(text=argument_error(error), tool_error=True)
    except CarArgumentError as error:
        return Reply(text=str(error), tool_error=True)
    text = await (
        asyncio.to_thread(report_json, report)
        if call.body.json_output
        else asyncio.to_thread(render, report, query)
    )
    return Reply(text=text, failed=not report.rows)


# The descriptions and order these two had as installed tools: the `offers` schema is built
# from their parameters.
_family.add_tool(availability, description="Public travel lookup.", structured_output=False)
_family.add_tool(cars, description="Public car lookup.", structured_output=False)


def definition() -> Tool:
    listed = offer_tool({item.name: item.parameters for item in _family.list_tools()})
    # A lookup writes only hearth's own cache.
    return listed.model_copy(update={"annotations": READS})


async def dispatch(name: str, body: ReplyCall) -> ToolResult:
    family = offer_family(name, body.arguments)
    if name == "offers":
        if family is None:
            raise ToolError("Provide a supported offers kind.")
        if family == "homes":
            from hearth.daemon.offer_homes import home_offers  # noqa: PLC0415

            return await home_offers(body)
        if family == "products":
            from hearth.daemon.offer_products import product_offers  # noqa: PLC0415

            return await product_offers(body)
        if family == "jobs":
            from hearth.daemon.offer_jobs import job_offers  # noqa: PLC0415

            return await job_offers(body)
        if family == "cars" and body.arguments.get("kind") in CAR_TOPICS:
            from hearth.daemon.offer_cars import car_offers  # noqa: PLC0415

            return await car_offers(body)
        name = family
        arguments = offer_arguments(family, body.arguments)
    else:
        arguments = body.arguments
    context: Context[None, None] = Context()
    result = await _family.call_tool(name, arguments, context)
    if not isinstance(result, (Reply, StreamingResponse)):
        raise UnexpectedToolError(f"Error executing tool {name}")
    return result


def argument_error(name: str, body: ReplyCall, error: ToolError) -> Reply | None:
    """Each family's own reply to arguments the SDK refused; None for every other error."""
    cause = error.__cause__
    family = offer_family(name, body.arguments)
    if family == "cars" and isinstance(cause, ValidationError):
        from hearth.offers.cars.reader import argument_error as car_argument_error  # noqa: PLC0415

        return Reply(text=car_argument_error(cause), tool_error=True)
    # The SDK validates the public arguments before the availability handler runs.
    if (
        family == "availability"
        and isinstance(cause, ValidationError)
        and not isinstance(error, UnexpectedToolError)
    ):
        from hearth.offers.availability.arguments import (  # noqa: PLC0415
            argument_error as travel_argument_error,
        )

        return Reply(text=travel_argument_error(cause, body.source), tool_error=True)
    return None
