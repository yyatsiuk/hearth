"""Run the product kind of `offers`: one product's current offers across several stores, or,
with `query` instead of `model`, the distinct products of a kind ("65 inch OLED TV")."""

import asyncio
from decimal import Decimal
from typing import Any, cast

from pydantic import ValidationError

from hearth.daemon.offer_reads import PublicReads
from hearth.daemon.reply_protocol import Reply, ReplyCall
from hearth.daemon.tool_support import current
from hearth.offers.cars.contracts import LIMIT_CAP
from hearth.offers.products.category import CategoryQuery
from hearth.offers.products.category_render import category_json, render_category
from hearth.offers.products.category_service import research_category
from hearth.offers.products.owner import owner_shops
from hearth.offers.products.query import DEFAULT_LIMIT, ProductQuery
from hearth.offers.products.reader import ProductReader
from hearth.offers.products.render import render
from hearth.offers.products.reply_json import report_json
from hearth.offers.products.service import research
from hearth.ports import ScrapeEngine
from hearth.tools.caller import arg, words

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
    "query",
}
_NEEDS = (
    'product needs model: the product as a person names it, such as "Sony WH-1000XM6", '
    'or query: a kind of product, such as "65 inch OLED TV".'
)


class ProductArgumentError(ValueError):
    """Fixed text that names the argument to fix without echoing its value."""


def _features(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    items = [value] if isinstance(value, str) else value
    if not isinstance(items, (list, tuple)) or not all(isinstance(i, str) for i in items):
        raise ProductArgumentError(f"Check {arg('features')}: use a list of short words.")
    return tuple(part.strip() for item in items for part in item.split(",") if part.strip())


def _price(value: Any, name: str) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ProductArgumentError(f"Check {arg(name)}: use a number of US dollars.")
    return Decimal(str(value))


def _text(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def product_query(arguments: dict[str, Any]) -> tuple[ProductQuery | CategoryQuery, bool]:
    """The validated query, and whether a larger limit was capped."""
    extra = sorted(k for k, v in arguments.items() if k not in _ACCEPTED and v is not None)
    if extra:
        raise ProductArgumentError(f"product does not take {', '.join(extra)}.")
    model, kind_of = _text(arguments.get("model")), _text(arguments.get("query"))
    if model and kind_of:
        raise ProductArgumentError(
            f"product takes {arg('model')} (one product) or {arg('query')} "
            "(a kind of product), not both."
        )
    if not model and not kind_of:
        raise ProductArgumentError(
            words(
                _NEEDS, "Use --model MODEL for one product or --query WORDS for a kind of product."
            )
        )
    if (market := arguments.get("market") or "new") not in ("new", "used"):
        raise ProductArgumentError(
            f"Check {arg('market')}: product takes new or used "
            "(used includes refurbished and open box)."
        )
    if (sort := arguments.get("sort") or "price") != "price":
        raise ProductArgumentError(
            words(
                "Check sort: product offers are sorted by price.",
                "Product offers are sorted by price.",
            )
        )
    limit = arguments.get("limit")
    capped = type(limit) is int and limit > LIMIT_CAP
    features = _features(arguments.get("features"))
    make = _text(arguments.get("make"))
    shared = {
        "market": market,
        "min_price": _price(arguments.get("min_price"), "min_price"),
        "max_price": _price(arguments.get("max_price"), "max_price"),
        "limit": LIMIT_CAP if capped else (limit if limit is not None else DEFAULT_LIMIT),
    }
    if kind_of:
        # A brand asked with a kind of product is a word every title must show.
        wanted = (make, *features) if make else features
        return CategoryQuery.model_validate(
            {"query": kind_of, "features": wanted, **shared}
        ), capped
    query = ProductQuery.model_validate(
        {
            "model": model,
            "make": make,
            "features": features,
            "sort": sort,
            "destination": arguments.get("destination"),
            **shared,
        }
    )
    return query, capped


def _argument_error(error: ValidationError) -> str:
    issue = error.errors(include_input=False, include_url=False)[0]
    path = [str(p) for p in issue["loc"] if isinstance(p, str)]
    message = issue["msg"].removeprefix("Value error, ")
    if path and path[0] == "destination":
        message = "use a five-digit US ZIP"
    return f"Check {arg(path[0])}: {message}." if path else f"{message}."


async def product_offers(body: ReplyCall) -> Reply:
    try:
        q, capped = product_query(body.arguments)
    except ValidationError as exc:
        return Reply(text=_argument_error(exc), tool_error=True)
    except ProductArgumentError as exc:
        return Reply(text=str(exc), tool_error=True)
    service = current.get().reads.service
    # The installed reply service always has one; a test's fixture service may not.
    engine = cast(ScrapeEngine, getattr(service, "engine", None))
    # PublicReads keeps the daemon's ten-minute memory of a store that refused.
    read = PublicReads().wrap(ProductReader(engine))
    # A store the owner set up as a connected shop is read through their browser when the
    # public reader misses it; None without such a shop or a connected browser (owner.py).
    owner = owner_shops(getattr(service, "connected", None), service.gate.settings, body.source)
    if isinstance(q, CategoryQuery):
        kinds = await research_category(q, read, owner=owner)
        failed = not kinds.products
        shown = category_json if body.json_output else render_category
        text = await asyncio.to_thread(shown, kinds)
    else:
        report = await research(q, read, owner=owner)
        failed = not report.offers
        text = await asyncio.to_thread(report_json if body.json_output else render, report)
    if capped and not body.json_output:
        first, newline, rest = text.partition("\n")
        text = f"{first} · {arg('limit')} capped at {LIMIT_CAP}{newline}{rest}"
    return Reply(text=text, failed=failed)
