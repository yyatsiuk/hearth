"""Parity check for the fixture-backed daemon reply adapter."""

import json
from collections.abc import Awaitable, Callable
from decimal import Decimal
from unittest.mock import patch

from mcp.types import TextContent
from typer.testing import CliRunner

from hearth.cli import app
from hearth.mcp.server import server
from hearth.offers.cars.contracts import CarQuery, Report, report_json
from hearth.offers.cars.render import render
from hearth.tools.reply import Reply, ReplyCall

ReplyAdapter = Callable[[str, ReplyCall], Awaitable[Reply]]


def cli_args(query: CarQuery) -> list[str]:
    args = ["offers", query.kind]
    for field, value in query.model_dump(exclude_none=True, exclude_defaults=True).items():
        if field == "kind":
            continue
        if field == "urls":
            for url in value:
                args.extend(("--url", url))
        elif field in {"years", "price_usd", "miles"}:
            args.extend(
                (
                    "--" + field.replace("_", "-"),
                    ":".join("" if bound is None else str(bound) for bound in value),
                )
            )
        else:
            args.extend(("--" + field.replace("_", "-"), str(value)))
    return args


def cli_parity(query: CarQuery, expected: Report, *, reply_once: ReplyAdapter) -> None:
    """Invoke the real CLI, patching only the socket adapter to a local fixture handler."""
    runner = CliRunner()
    args = cli_args(query)
    # The command line imports `reply_once` inside its function, so the name is looked up
    # on `hearth.daemon.one_shot` at call time; that is where the patch must go.
    with patch("hearth.daemon.one_shot.reply_once", reply_once):
        text = runner.invoke(app, args)
        normalized = runner.invoke(app, [*args, "--json"])
    if text.exit_code or normalized.exit_code:
        raise AssertionError("Car CLI text or JSON invocation failed")
    if text.stdout.rstrip("\n") != render(expected, query):
        raise AssertionError("Car CLI text differs from the replay report")
    actual = json.loads(normalized.stdout, parse_float=Decimal)
    if isinstance(actual, dict) and "result" in actual:
        actual = actual["result"]
    if actual != json.loads(report_json(expected), parse_float=Decimal):
        raise AssertionError("Car CLI JSON differs from the replay report")


async def mcp_parity(query: CarQuery, expected: Report, *, reply_once: ReplyAdapter) -> None:
    """Invoke the real MCP server entry point with the same fixture reply adapter."""
    # Same deferred import inside `_Server._reply`.
    with patch("hearth.daemon.one_shot.reply_once", reply_once):
        result = await server.call_tool(
            "offers", query.model_dump(mode="json", exclude_none=True, exclude_defaults=True)
        )
    if result.is_error or not result.content or not isinstance(result.content[0], TextContent):
        raise AssertionError("Car MCP invocation failed")
    if result.content[0].text != render(expected, query):
        raise AssertionError("Car MCP text differs from the replay report")
