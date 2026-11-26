"""Run the product kind of `offers`: one product's current offers across several stores."""

import asyncio
from decimal import Decimal
from typing import Any, cast

from pydantic import ValidationError

from hearth.cars.contracts import LIMIT_CAP
from hearth.daemon.offer_reads import PublicReads
from hearth.daemon.reply_protocol import Reply, ReplyCall
from hearth.daemon.tool_support import current
from hearth.ports import ScrapeEngine
from hearth.products.query import DEFAULT_LIMIT, ProductQuery
from hearth.products.reader import ProductReader
from hearth.products.render import render
from hearth.products.reply_json import report_json
from hearth.products.service import research

_ACCEPTED = {
    "kind",
    "model",
    "make",
    "features",
    "market",
    "min_price",
    "max_price",
    "limit",
    "sort",
    "destination",
}


class ProductArgumentError(ValueError):
    """Fixed text that names the argument to fix without echoing its value."""


def _features(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    items = [value] if isinstance(value, str) else value
    if not isinstance(items, (list, tuple)) or not all(isinstance(i, str) for i in items):
        raise ProductArgumentError("Check features: use a list of short words.")
    return tuple(part.strip() for item in items for part in item.split(",") if part.strip())


def _price(value: Any, name: str) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ProductArgumentError(f"Check {name}: use a number of US dollars.")
    return Decimal(str(value))


def product_query(arguments: dict[str, Any]) -> tuple[ProductQuery, bool]:
    """The validated query, and whether a larger limit was capped."""
    extra = sorted(k for k, v in arguments.items() if k not in _ACCEPTED and v is not None)
    if extra:
        raise ProductArgumentError(f"product does not take {', '.join(extra)}.")
    model = arguments.get("model")
    if not isinstance(model, str) or not model.strip():
        raise ProductArgumentError(
            'product needs model: the product as a person names it, such as "Sony WH-1000XM6".'
        )
    if (market := arguments.get("market") or "new") not in ("new", "used"):
        raise ProductArgumentError(
            "Check market: product takes new or used (used includes refurbished and open box)."
        )
    if (sort := arguments.get("sort") or "price") != "price":
        raise ProductArgumentError("Check sort: product offers are sorted by price.")
    limit = arguments.get("limit")
    capped = type(limit) is int and limit > LIMIT_CAP
    query = ProductQuery.model_validate(
        {
            "model": model,
            "make": arguments.get("make"),
            "features": _features(arguments.get("features")),
            "market": market,
            "min_price": _price(arguments.get("min_price"), "min_price"),
            "max_price": _price(arguments.get("max_price"), "max_price"),
            "limit": LIMIT_CAP if capped else (limit if limit is not None else DEFAULT_LIMIT),
            "sort": sort,
            "destination": arguments.get("destination"),
        }
    )
    return query, capped


def _argument_error(error: ValidationError) -> str:
    issue = error.errors(include_input=False, include_url=False)[0]
    path = [str(p) for p in issue["loc"] if isinstance(p, str)]
    message = issue["msg"].removeprefix("Value error, ")
    if path and path[0] == "destination":
        message = "use a five-digit US ZIP"
    return f"Check {path[0]}: {message}." if path else f"{message}."


async def product_offers(body: ReplyCall) -> Reply:
    try:
        q, capped = product_query(body.arguments)
    except ValidationError as exc:
        return Reply(text=_argument_error(exc), tool_error=True)
    except ProductArgumentError as exc:
        return Reply(text=str(exc), tool_error=True)
    # The installed reply service always has one; a test's fixture service may not.
    engine = cast(ScrapeEngine, getattr(current.get().reads.service, "engine", None))
    # PublicReads keeps the daemon's ten-minute memory of a store that refused.
    report = await research(q, PublicReads().wrap(ProductReader(engine)))
    if body.json_output:
        return Reply(text=await asyncio.to_thread(report_json, report), failed=not report.offers)
    text = await asyncio.to_thread(render, report)
    if capped:
        first, newline, rest = text.partition("\n")
        text = f"{first} · limit capped at {LIMIT_CAP}{newline}{rest}"
    return Reply(text=text, failed=not report.offers)
