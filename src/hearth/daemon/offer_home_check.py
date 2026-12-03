"""`home_check` arguments: a listing address in `urls`, or a place, beds and the asked price.

Rent or sale is said with the existing `topic` field (`rent`, the default, or `sale`), so the
check adds no parameter for it; `sqft` is the one new field.
"""

import asyncio
from decimal import Decimal
from typing import Any

from hearth.daemon.reply_protocol import Reply
from hearth.offers.cars.contracts import LIMIT_CAP
from hearth.offers.homes.check_render import check_json, render_check
from hearth.offers.homes.check_service import CheckAsk, CheckError, research_check
from hearth.offers.homes.places import parse_destination
from hearth.offers.homes.service import ReadPage
from hearth.tools.caller import arg

_ACCEPTED = {
    "kind",
    "urls",
    "destination",
    "radius_mi",
    "beds",
    "baths",
    "sqft",
    "max_price",
    "topic",
    "limit",
}


def _whole(value: Any, name: str, low: int, high: int) -> int | None:
    if value is None:
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if type(value) is not int or not low <= value <= high:
        raise CheckError(f"Check {arg(name)}: use a whole number from {low:,} to {high:,}.")
    return value


def _beds(value: Any) -> int | None:
    if isinstance(value, (list, tuple)) and len(value) == 2 and value[0] == value[1]:
        value = value[0]
    if value is not None and (type(value) is not int or not 0 <= value <= 20):
        raise CheckError(f"Check {arg('beds')}: home_check takes one number (0 is a studio).")
    return value


def _url(value: Any) -> str | None:
    if value is None:
        return None
    items = [value] if isinstance(value, str) else value
    if not isinstance(items, (list, tuple)) or len(items) != 1 or not isinstance(items[0], str):
        raise CheckError(f"home_check takes one listing address in {arg('urls')}.")
    return str(items[0])


def check_ask(arguments: dict[str, Any]) -> CheckAsk:
    extra = sorted(k for k, v in arguments.items() if k not in _ACCEPTED and v is not None)
    if extra:
        raise CheckError(f"home_check does not take {', '.join(extra)}.")
    topic = arguments.get("topic") or "rent"
    if topic not in {"rent", "sale"}:
        raise CheckError("home_check topics: rent, sale.")
    url = _url(arguments.get("urls"))
    destination = arguments.get("destination")
    if url is None and destination is None:
        raise CheckError(
            f"home_check needs one listing address in {arg('urls')}, "
            f"or {arg('destination')} and {arg('beds')}."
        )
    try:
        place = parse_destination(destination) if isinstance(destination, str) else None
    except ValueError as exc:
        raise CheckError(f"Check {arg('destination')}: {exc}.") from None
    radius = _whole(arguments.get("radius_mi"), "radius_mi", 1, 50)
    if radius is not None and (place is None or place.zip is None):
        raise CheckError(f"Check {arg('radius_mi')}: it needs a ZIP destination.")
    baths = arguments.get("baths")
    if baths is not None and (isinstance(baths, bool) or not isinstance(baths, (int, float))):
        raise CheckError(f"Check {arg('baths')}: use a number.")
    price = _whole(arguments.get("max_price"), "max_price", 1, 100_000_000)
    return CheckAsk(
        topic="sale" if topic == "sale" else "rent",
        place=place,
        radius_mi=radius,
        beds=_beds(arguments.get("beds")),
        baths=Decimal(str(baths)) if baths is not None else None,
        sqft=_whole(arguments.get("sqft"), "sqft", 100, 50_000),
        price=Decimal(price) if price is not None else None,
        url=url,
        limit=min(_whole(arguments.get("limit"), "limit", 1, 1000) or 5, LIMIT_CAP),
    )


async def home_check(arguments: dict[str, Any], read: ReadPage, *, json_output: bool) -> Reply:
    try:
        report = await research_check(check_ask(arguments), read)
    except CheckError as exc:
        return Reply(text=str(exc), tool_error=True)
    failed = not report.standing.comparables
    if json_output:
        return Reply(text=await asyncio.to_thread(check_json, report), failed=failed)
    return Reply(text=await asyncio.to_thread(render_check, report), failed=failed)
