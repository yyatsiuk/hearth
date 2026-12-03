"""Would the daemon accept this tool call? The checks a call meets before anything is read.

Used by evals/tools/tool_calls.py. Each check is the registered input model of the tool in
this checkout, plus the argument checks the tool runs before its first read: `offset` with
`query` for scrape, the target and date for changes, the job id for crawl_status, and for
`offers` the checks of its kind (travel, cars, homes, products, jobs). Nothing is fetched.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from hearth.answers.records.runtime import runtime_name
from hearth.changes.target import parse_since, parse_target
from hearth.daemon import tool_registry
from hearth.daemon.client import _job_path
from hearth.daemon.offer_car_plan import plan
from hearth.daemon.offer_home_check import check_ask
from hearth.daemon.offer_homes import home_query
from hearth.daemon.offer_jobs import job_query
from hearth.daemon.offer_products import product_query
from hearth.offers import tool as offer_tools
from hearth.offers.availability.query import Lookup
from hearth.offers.schema import CAR_TOPICS, offer_arguments, offer_family
from hearth.output.document import validate_offset
from hearth.tools.registration import tool_manager

tool_registry.load_tools()


def _offer_problem(arguments: dict[str, Any]) -> str:
    family = offer_family("offers", arguments)
    if family is None:
        return "Provide a supported offers kind."
    if family == "homes":
        (check_ask if arguments["kind"] == "home_check" else home_query)(arguments)
    elif family == "products":
        product_query(arguments)
    elif family == "jobs":
        job_query(arguments)
    elif family == "cars" and arguments["kind"] in CAR_TOPICS:
        plan(arguments)
    else:
        registered = offer_tools._family.get_tool(family)  # the older availability and cars
        assert registered is not None
        values = registered.fn_metadata.validate_arguments(offer_arguments(family, arguments))
        if family == "availability" and (issue := Lookup.model_validate(values).unsupported):
            return f"unsupported: {issue}"
    return ""


def problem(name: str, arguments: dict[str, Any]) -> str:
    """Empty when the daemon would accept the call before reading anything, else why not."""
    try:
        if name == "offers":
            return _offer_problem(arguments)
        registered = tool_manager.get_tool(name)
        if registered is None:
            return f"unknown tool {name}"
        registered.fn_metadata.validate_arguments(arguments)
        if name == "scrape":
            validate_offset(arguments.get("query"), arguments.get("offset"))
        if name == "crawl_status":
            _job_path(arguments["job_id"])
        if name == "changes" and runtime_name(arguments["target"]) is None:
            parse_target(arguments["target"])
            since = arguments.get("since")
            if since and since.strip().casefold() != "latest":
                parse_since(since, date.today())
    except Exception as error:  # every refusal is a value here: ValidationError, ToolError...
        lines = str(error).strip().splitlines()[:3]
        return f"{type(error).__name__}: {' | '.join(lines)[:240]}"
    return ""
