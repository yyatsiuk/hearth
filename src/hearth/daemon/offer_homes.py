"""Run the housing kinds of `offers`: home_rent, home_sale and home_check."""

import asyncio
from decimal import Decimal
from typing import Any, cast

from pydantic import ValidationError

from hearth.daemon.offer_home_check import home_check
from hearth.daemon.offer_reads import PublicReads
from hearth.daemon.reply_protocol import Reply, ReplyCall
from hearth.daemon.tool_support import current
from hearth.engine.snapshot.model import PageSnapshot
from hearth.models import Document
from hearth.offers.cars.contracts import LIMIT_CAP, ReadTarget
from hearth.offers.homes.contracts import HomeQuery
from hearth.offers.homes.export import report_json
from hearth.offers.homes.places import parse_destination
from hearth.offers.homes.reader import read_page
from hearth.offers.homes.render import render
from hearth.offers.homes.service import ReadPage, research_homes
from hearth.ports import ScrapeEngine
from hearth.tools.caller import arg, words

HOME_KINDS = {"home_rent": "rent", "home_sale": "sale"}
_ACCEPTED = {
    "kind",
    "destination",
    "radius_mi",
    "min_price",
    "max_price",
    "beds",
    "baths",
    "features",
    "state",
    "limit",
    "sort",
}


class HomeArgumentError(ValueError):
    """Fixed text that names the argument to fix without echoing its value."""


def _whole(value: Any, name: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if type(value) is not int:
        raise HomeArgumentError(f"Check {arg(name)}: use a whole number of dollars.")
    return value


def _beds(value: Any) -> tuple[int | None, int | None] | None:
    if value is None:
        return None
    if type(value) is int:
        return value, value
    if isinstance(value, (list, tuple)) and len(value) == 2:
        return value[0], value[1]
    raise HomeArgumentError(
        words(
            "Check beds: use one number (0 is a studio) or [low, high].",
            "Use --beds N (0 is a studio) or --beds LOW:HIGH.",
        )
    )


def _features(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    items = [value] if isinstance(value, str) else value
    if not isinstance(items, (list, tuple)) or not all(isinstance(i, str) for i in items):
        raise HomeArgumentError(f"Check {arg('features')}: use a list of short words.")
    return tuple(part.strip() for item in items for part in item.split(",") if part.strip())


def home_query(arguments: dict[str, Any]) -> tuple[HomeQuery, bool]:
    """The validated query, and whether a larger limit was capped."""
    extra = sorted(k for k, v in arguments.items() if k not in _ACCEPTED and v is not None)
    kind = arguments["kind"]
    if extra:
        raise HomeArgumentError(f"{kind} does not take {', '.join(extra)}.")
    if not isinstance(destination := arguments.get("destination"), str):
        raise HomeArgumentError(
            f"{kind} needs {arg('destination')}: a ZIP, City, ST or Neighbourhood, City, ST."
        )
    low, high = (
        _whole(arguments.get("min_price"), "min_price"),
        _whole(arguments.get("max_price"), "max_price"),
    )
    limit = arguments.get("limit")
    capped = type(limit) is int and limit > LIMIT_CAP
    baths = arguments.get("baths")
    query = HomeQuery.model_validate(
        {
            "kind": HOME_KINDS[kind],
            "place": parse_destination(destination),
            "radius_mi": arguments.get("radius_mi"),
            "price": (low, high) if low is not None or high is not None else None,
            "beds": _beds(arguments.get("beds")),
            "baths": Decimal(str(baths))
            if isinstance(baths, (int, float)) and not isinstance(baths, bool)
            else baths,
            "features": _features(arguments.get("features")),
            "state": arguments.get("state") or "active",
            "limit": LIMIT_CAP if capped else (limit if limit is not None else 10),
            "sort": arguments.get("sort"),
        }
    )
    return query, capped


def _reader() -> ReadPage:
    # The installed reply service always has one; a test's fixture service may not.
    engine = cast(ScrapeEngine, getattr(current.get().reads.service, "engine", None))
    pool = PublicReads()

    async def read(target: ReadTarget) -> tuple[Document, PageSnapshot | None]:
        return await read_page(engine, pool, target)

    return read


def _argument_error(error: ValidationError) -> str:
    issue = error.errors(include_input=False, include_url=False)[0]
    path = [str(p) for p in issue["loc"] if isinstance(p, str)]
    name = (
        {"place": "destination", "price": "min_price/max_price"}.get(path[0], path[0])
        if path
        else ""
    )
    message = issue["msg"].removeprefix("Value error, ")
    return (
        f"Check {'/'.join(arg(n) for n in name.split('/'))}: {message}." if name else f"{message}."
    )


async def home_offers(body: ReplyCall) -> Reply:
    if body.arguments.get("kind") == "home_check":
        return await home_check(body.arguments, _reader(), json_output=body.json_output)
    try:
        q, capped = home_query(body.arguments)
    except ValidationError as exc:
        return Reply(text=_argument_error(exc), tool_error=True)
    except HomeArgumentError as exc:
        return Reply(text=str(exc), tool_error=True)
    except ValueError as exc:
        return Reply(text=f"Check {arg('destination')}: {exc}.", tool_error=True)
    report = await research_homes(q, _reader())
    if body.json_output:
        text = await asyncio.to_thread(report_json, q, report)
        return Reply(text=text, failed=not report.homes)
    text = await asyncio.to_thread(render, q, report)
    if capped:
        first, newline, rest = text.partition("\n")
        text = f"{first} · {arg('limit')} capped at {LIMIT_CAP}{newline}{rest}"
    return Reply(text=text, failed=not report.homes)
