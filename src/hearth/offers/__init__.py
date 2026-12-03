"""Register the optional offer tool, command bindings and browser hooks."""

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from mcp.server.mcpserver.exceptions import ToolError
    from mcp.types import Tool
    from playwright.async_api import CDPSession, Page
    from starlette.responses import StreamingResponse

    from hearth.engine.snapshot.page import PageSnapshot
    from hearth.models import Document
    from hearth.registry import Registry, SessionReading
    from hearth.tools.reply import Reply, ReplyCall


def problem_series(arguments: Mapping[str, Any]) -> bool:
    """The paced model-year series: problems, or a record topic over a year range."""
    topic, years = arguments.get("topic"), arguments.get("years")
    ranged = isinstance(years, (list, tuple)) and len(years) == 2 and years[0] != years[1]
    return topic == "problems" or (topic in {"complaints", "recalls", "investigations"} and ranged)


def _definition() -> "Tool":
    from hearth.offers.tool import definition  # noqa: PLC0415 - catalog construction

    return definition()


async def _dispatch(name: str, body: "ReplyCall") -> "Reply | StreamingResponse":
    from hearth.offers.tool import dispatch  # noqa: PLC0415 - tool execution only

    return await dispatch(name, body)


def _argument_error(name: str, body: "ReplyCall", error: "ToolError") -> "Reply | None":
    from hearth.offers.tool import argument_error  # noqa: PLC0415 - tool execution only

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
