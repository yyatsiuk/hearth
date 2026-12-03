"""Run the job kind of `offers`: postings across job sites and an employer's own board."""

import asyncio
from datetime import date
from decimal import Decimal
from typing import Any, cast

from pydantic import ValidationError

from hearth.daemon.offer_reads import PublicReads
from hearth.daemon.reply_protocol import Reply, ReplyCall
from hearth.daemon.tool_support import current
from hearth.engine.snapshot.model import PageSnapshot
from hearth.models import Document
from hearth.offers.cars.contracts import LIMIT_CAP, ReadTarget
from hearth.offers.jobs import posting_pay
from hearth.offers.jobs.contracts import DEFAULT_LIMIT, JobQuery
from hearth.offers.jobs.places import destination
from hearth.offers.jobs.reader import read_page
from hearth.offers.jobs.render import render, report_json
from hearth.offers.jobs.service import research
from hearth.ports import ScrapeEngine
from hearth.tools.caller import arg

_ACCEPTED = {
    "kind",
    "query",
    "employer",
    "destination",
    "radius_mi",
    "min_price",
    "start",
    "features",
    "limit",
    "sort",
}


class JobArgumentError(ValueError):
    """Fixed text that names the argument to fix without echoing its value."""


def _features(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    items = [value] if isinstance(value, str) else value
    if not isinstance(items, (list, tuple)) or not all(isinstance(i, str) for i in items):
        raise JobArgumentError(f"Check {arg('features')}: use a list of short words.")
    return tuple(part.strip() for item in items for part in item.split(",") if part.strip())


def _pay(value: Any) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise JobArgumentError(f"Check {arg('min_price')}: use yearly pay in whole US dollars.")
    return Decimal(str(value))


def _start(value: Any) -> date | None:
    if value is None:
        return None
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        raise JobArgumentError(f"Check {arg('start')}: use a date such as 2026-11-01.") from None


def job_query(arguments: dict[str, Any]) -> tuple[JobQuery, bool]:
    """The validated query, and whether a larger limit was capped."""
    extra = sorted(k for k, v in arguments.items() if k not in _ACCEPTED and v is not None)
    if extra:
        raise JobArgumentError(f"job does not take {', '.join(extra)}.")
    text = arguments.get("query")
    if not isinstance(text, str) or not text.strip():
        raise JobArgumentError(
            f"job needs {arg('query')}: the title or keywords as a person types them, "
            'such as "data engineer".'
        )
    where = arguments.get("destination")
    if where is not None and not isinstance(where, str):
        raise JobArgumentError(f"Check {arg('destination')}: use City, ST, a state or remote.")
    try:
        place = destination(where) if where else None
    except ValueError:
        raise JobArgumentError(
            f"Check {arg('destination')}: use City, ST, a state, remote, or City, ST or remote."
        ) from None
    if (sort := arguments.get("sort") or "newest") not in ("newest", "pay"):
        raise JobArgumentError(f"Check {arg('sort')}: job postings sort by newest or pay.")
    limit = arguments.get("limit")
    capped = type(limit) is int and limit > LIMIT_CAP
    query = JobQuery.model_validate(
        {
            "query": text,
            "employer": arguments.get("employer"),
            "place": place,
            "radius_mi": arguments.get("radius_mi"),
            "min_pay": _pay(arguments.get("min_price")),
            "start": _start(arguments.get("start")),
            "features": _features(arguments.get("features")),
            "limit": LIMIT_CAP if capped else (limit if limit is not None else DEFAULT_LIMIT),
            "sort": sort,
        }
    )
    return query, capped


def _argument_error(error: ValidationError) -> str:
    issue = error.errors(include_input=False, include_url=False)[0]
    path = [str(p) for p in issue["loc"] if isinstance(p, str)]
    names = {"place": "destination", "min_pay": "min_price"}
    name = names.get(path[0], path[0]) if path else ""
    message = issue["msg"].removeprefix("Value error, ")
    if name in {"query", "employer"} and "pattern" in message:
        message = "use up to 80 letters, digits and ordinary punctuation"
    return f"Check {arg(name)}: {message}." if name else f"{message}."


async def job_offers(body: ReplyCall) -> Reply:
    try:
        q, capped = job_query(body.arguments)
    except ValidationError as exc:
        return Reply(text=_argument_error(exc), tool_error=True)
    except JobArgumentError as exc:
        return Reply(text=str(exc), tool_error=True)
    # The installed reply service always has one; a test's fixture service may not.
    engine = cast(ScrapeEngine, getattr(current.get().reads.service, "engine", None))
    pool = PublicReads()
    # A shown posting's own record or page, read for its pay: up to 8 on one host.
    postings = PublicReads(max_per_host=posting_pay.READS)

    async def read(target: ReadTarget) -> tuple[Document, PageSnapshot | None]:
        return await read_page(engine, postings if target.role == "detail" else pool, target)

    report = await research(q, read)
    if body.json_output:
        return Reply(text=await asyncio.to_thread(report_json, report), failed=not report.jobs)
    text = await asyncio.to_thread(render, report)
    if capped:
        first, newline, rest = text.partition("\n")
        text = f"{first} · {arg('limit')} capped at {LIMIT_CAP}{newline}{rest}"
    return Reply(text=text, failed=not report.jobs)
