"""What the priced-offer kinds add to the core, which runs whole without them.

The offer kinds (travel, cars, homes, jobs and products: `OFFER_PACKAGES`, `OFFER_MODULES`
and `hearth/daemon/offer_*.py`) add one MCP tool, command-line groups and commands, and
page hooks the reader runs around a browser read. The core imports none of their modules.
`loaded()` imports the one module `REGISTRATION` names and keeps what its `register()`
returns. When that module or an offer package it needs is not installed, the core has
an empty registry; any other error inside the offer code propagates (docs/DESIGN.md
section 8, The offer kinds are optional).
"""

import importlib
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from functools import cache
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    import typer
    from mcp.server.mcpserver.exceptions import ToolError
    from mcp.types import Tool
    from playwright.async_api import CDPSession, Page
    from starlette.responses import StreamingResponse

    from hearth.engine.snapshot.page import PageSnapshot
    from hearth.models import Document
    from hearth.tools.reply import Reply, ReplyCall

log = logging.getLogger(__name__)

# The one module the core imports by name. The round that moves the offer packages
# changes this name and nothing else in the core.
REGISTRATION = "hearth.offers"
OFFER_PACKAGES = (
    "hearth.offers",
    "hearth.offers.availability",
    "hearth.offers.cars",
    "hearth.offers.homes",
    "hearth.offers.jobs",
    "hearth.offers.products",
)
# The registration and CLI modules also count as optional when absent.
OFFER_MODULES = (
    "hearth.offers",
    "hearth.offers.availability.types",
    "hearth.offers.cli_cars",
    "hearth.offers.cli_offers",
    "hearth.offers.tool",
)
OFFER_MODULE_PREFIX = "hearth.daemon.offer_"
# A call that names the offer tool while the offer kinds are absent gets this, not a traceback.
ABSENT_TOOL = "offers"
NOT_INSTALLED = "The priced-offer tools (offers) are not installed in this hearth."


def offer_module(name: str) -> bool:
    """Whether the dotted module name belongs to the offer kinds."""
    return (
        name in OFFER_MODULES
        or name.startswith(OFFER_MODULE_PREFIX)
        or any(name == package or name.startswith(package + ".") for package in OFFER_PACKAGES)
    )


type ToolResult = Reply | StreamingResponse


@dataclass(frozen=True)
class CallFacts:
    """What the daemon and its client keep for one name a call can use."""

    # Stop the work when the caller disconnects.
    stop_on_disconnect: bool = False
    # The usage-statistics category; None keeps the call's own name.
    stats: str | None = None
    # Whether these arguments need the long read timeout of a paced series of reads.
    long_read: Callable[[Mapping[str, Any]], bool] | None = None


@dataclass(frozen=True)
class RegisteredTool:
    """An MCP tool the core lists before its own and dispatches to the registering side."""

    name: str
    # Every name a call may use, the listed one included (older clients use hidden ones).
    calls: Mapping[str, CallFacts]
    definition: Callable[[], "Tool"]
    dispatch: Callable[[str, "ReplyCall"], Awaitable[ToolResult]]
    # The reply for a call whose arguments failed, or None for the core's own reply.
    argument_error: Callable[[str, "ReplyCall", "ToolError"], "Reply | None"]


@dataclass(frozen=True)
class CliCommand:
    name: str
    callback: Callable[..., None]
    hidden: bool = False
    help: str | None = None


@dataclass(frozen=True)
class CliGroup:
    name: str
    app: "typer.Typer"


class BeforeSnapshot(Protocol):
    """Waits on a page it owns before the reader takes its snapshot."""

    async def __call__(
        self,
        page: "Page",
        url: str,
        deadline: float,
        /,
        *,
        public: bool,
        readings: tuple["SessionReading", ...],
    ) -> None: ...


class SessionReading(Protocol):
    """What a hook observed on the browser session, added to the document afterwards."""

    async def enrich(
        self, document: "Document", snapshot: "PageSnapshot", deadline: float, /
    ) -> "Document": ...


class SessionObserver(Protocol):
    """Starts observing the browser session of a page it owns, or returns None."""

    def __call__(self, session: "CDPSession | None", url: str, /) -> SessionReading | None: ...


class SnapshotRewrite(Protocol):
    """Rewrites the document of a page it owns from that page's snapshot."""

    def __call__(self, document: "Document", snapshot: "PageSnapshot", /) -> "Document": ...


@dataclass(frozen=True)
class PageHooks:
    before_snapshot: tuple[BeforeSnapshot, ...] = ()
    observe_session: tuple[SessionObserver, ...] = ()
    rewrite: tuple[SnapshotRewrite, ...] = ()


@dataclass(frozen=True)
class Registry:
    tools: tuple[RegisteredTool, ...] = ()
    commands: tuple[CliCommand, ...] = ()
    groups: tuple[CliGroup, ...] = ()
    hooks: PageHooks = field(default_factory=PageHooks)


EMPTY = Registry()


def _absent(error: ModuleNotFoundError) -> bool:
    # A whole offer package or module is not there. A module missing inside an offer package
    # that is there is a bug in the offer code, and propagates.
    name = error.name or ""
    return name in {REGISTRATION, *OFFER_PACKAGES, *OFFER_MODULES} or (
        name.startswith(OFFER_MODULE_PREFIX) and "." not in name.removeprefix(OFFER_MODULE_PREFIX)
    )


@cache
def loaded() -> Registry:
    """What the offer kinds registered, or an empty registry when they are not installed."""
    try:
        registry: Registry = importlib.import_module(REGISTRATION).register()
    except ModuleNotFoundError as error:
        if not _absent(error):
            raise
        log.debug("Priced-offer kinds not installed (%s missing)", error.name)
        return EMPTY
    return registry


def present() -> bool:
    return loaded() != EMPTY


def tool(name: str) -> RegisteredTool | None:
    """The registered tool a call by this name goes to."""
    return next((entry for entry in loaded().tools if name in entry.calls), None)


def facts(name: str) -> CallFacts:
    entry = tool(name)
    return entry.calls[name] if entry else CallFacts()


async def before_snapshot(
    page: "Page", url: str, deadline: float, *, public: bool, observed: "PageReadings | None"
) -> None:
    for hook in loaded().hooks.before_snapshot:
        await hook(
            page, url, deadline, public=public, readings=observed.readings if observed else ()
        )


@dataclass(frozen=True)
class PageReadings:
    readings: tuple[SessionReading, ...]

    async def enrich(
        self, document: "Document", snapshot: "PageSnapshot", deadline: float
    ) -> "Document":
        for reading in self.readings:
            document = await reading.enrich(document, snapshot, deadline)
        return document


def observe_session(session: "CDPSession | None", url: str) -> PageReadings | None:
    readings = tuple(
        reading
        for observe in loaded().hooks.observe_session
        if (reading := observe(session, url)) is not None
    )
    return PageReadings(readings) if readings else None


def rewrite(document: "Document", snapshot: "PageSnapshot") -> "Document":
    for hook in loaded().hooks.rewrite:
        document = hook(document, snapshot)
    return document
