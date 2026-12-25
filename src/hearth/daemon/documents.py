"""Keep admission reasons and individual page failures visible at service boundaries."""

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, nullcontext
from datetime import date
from typing import TYPE_CHECKING, cast

from hearth import registry
from hearth.changes.models import ChangesReport, Target
from hearth.daemon.tool_support import current
from hearth.egress.context import RouteTrace
from hearth.egress.errors import EgressUnavailable
from hearth.egress.selection import selected_route_name
from hearth.engine.extract.posting.board_line import WARNING as BOARD_LIST
from hearth.engine.extract.posting.board_line import with_pointer
from hearth.models import BlockInfo, Document, ScrapeOptions
from hearth.policy.gate import PRIVATE_ADDRESS_GUIDANCE
from hearth.ports import Gatekeeper, ScrapeEngine
from hearth.reading.journal import page_read
from hearth.tools.sets import listed

if TYPE_CHECKING:
    from hearth.engine.http_first.ahead import Ahead
    from hearth.engine.ladder.finishing_reads import FinishingReads
    from hearth.engine.result import ScrapeResult

from hearth.reading.pages import _route_failure, failed_document, scrape_page


def _absolute_advice(url: str) -> str:
    """A link from a reply that wrote its own host once starts with `/` (output/link_text.py)."""
    if url.startswith("//"):
        return f"Add the scheme: https:{url}"
    if url.startswith("/"):
        return (
            f"Add the host: https://HOST{url} (HOST is the host that the header of the page "
            "it came from names for links starting with /)."
        )
    return "Use an absolute http:// or https:// URL."


def for_caller(document: Document) -> Document:
    """A job board's line names the call that reads the whole board as this caller can make
    it: the `offers` tool when its MCP session lists it, otherwise the command, and nothing
    when the offer kinds are not installed (engine/extract/posting/board_line.py)."""
    if BOARD_LIST not in document.diagnostics.warnings or registry.tool("offers") is None:
        return document
    call = current.get(None)
    names = listed(call.body.tool_set) if call and call.body.source == "mcp" else frozenset()
    if call and call.body.source == "mcp" and names is not None and "offers" not in names:
        return document
    return with_pointer(document, tool=names is None or "offers" in names)


class AdmittedEngine:
    def __init__(self, engine: ScrapeEngine, gate: Gatekeeper) -> None:
        self._engine, self._gate = engine, gate

    @asynccontextmanager
    async def operation(self) -> AsyncIterator[None]:
        operation = getattr(self._engine, "operation", None)
        async with operation() if operation else nullcontext():
            yield

    @property
    def finishing(self) -> "FinishingReads | None":
        """Reads that go on behind an early reply; None for an engine without Chrome's tabs."""
        return getattr(self._engine, "finishing", None)

    async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
        with page_read(url) as page:
            return page.returned(await self._scrape(url, options))

    def ask_ahead(self, url: str, options: ScrapeOptions) -> "Ahead | None":
        """A page's plain request before its read is decided; the engine applies the policy."""
        ask = getattr(self._engine, "ask_ahead", None)
        return cast("Ahead | None", ask(url, options)) if ask is not None else None

    async def _scrape(self, url: str, options: ScrapeOptions | None) -> Document:
        admission = await self._gate.allows(url)
        if admission.allowed:
            try:
                route = await selected_route_name(self._gate, url)
            except EgressUnavailable as exc:
                return _route_failure(url, exc.route)
            except PermissionError as exc:
                admission = admission.model_copy(update={"allowed": False, "reason": str(exc)})
            else:
                # Map and crawl construct new page reads, including in child tasks.
                # Apply the initiating CLI restriction before the engine resolves its cache key.
                if (call := current.get(None)) and call.body.no_fallback:
                    options = (options or ScrapeOptions()).model_copy(update={"fallback": False})
                document = for_caller(await scrape_page(self._engine, url, options))
                return (
                    document
                    if document.diagnostics.egress_routes
                    else RouteTrace(route, "").stamp(document)
                )
        reason = admission.reason or "URL refused by policy"
        if "Conflicting machine egress routes" in reason:
            return _route_failure(url, admission.egress)
        if "Private or non-public" in reason:
            kind, step = "private_address", PRIVATE_ADDRESS_GUIDANCE
        elif "Only absolute http and https" in reason:
            kind, step = "unsupported_scheme", _absolute_advice(url)
        elif "DNS resolution" in reason:
            kind, step = "dns", "Check the hostname and DNS resolver."
        else:
            kind, step = "policy", "Check the URL and host policy in config.toml. " + reason
        return RouteTrace(admission.egress, "").stamp(
            failed_document(url, reason, BlockInfo(kind=kind, evidence=reason, suggestion=step))
        )

    async def changes(self, target: Target, since: date, changelogs: bool = True) -> ChangesReport:
        # Each API request is admitted and paced on its own inside the engine (FetchContext).
        read = getattr(self._engine, "changes", None)
        if read is None:
            raise ValueError("This engine does not read package changes")
        return await cast(Callable[[Target, date, bool], Awaitable[ChangesReport]], read)(
            target, since, changelogs
        )

    async def inventory_artifact(self, url: str, options: ScrapeOptions) -> "ScrapeResult | None":
        """Use the engine's admitted artifact path when it supports snapshots."""
        read = getattr(self._engine, "scrape_with_artifact", None)
        if read is None:
            return None
        capture = cast(Callable[[str, ScrapeOptions], Awaitable["ScrapeResult"]], read)
        with page_read(url) as page:
            result = await capture(url, options)
            page.returned(result.document)
            return result

    async def close(self) -> None:
        await self._engine.close()
