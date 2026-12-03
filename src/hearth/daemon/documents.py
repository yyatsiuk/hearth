"""Keep admission reasons and individual page failures visible at service boundaries."""

import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager, nullcontext
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, cast

from hearth import registry
from hearth.changes.models import ChangesReport, Target
from hearth.daemon.tool_support import current
from hearth.egress.context import RouteTrace
from hearth.egress.errors import EgressUnavailable
from hearth.egress.selection import selected_route_name
from hearth.engine.job_board_line import WARNING as BOARD_LIST
from hearth.engine.job_board_line import with_pointer
from hearth.models import BlockInfo, Document, ScrapeOptions
from hearth.output.render import save_document
from hearth.policy.gate import PRIVATE_ADDRESS_GUIDANCE
from hearth.ports import Gatekeeper, ScrapeEngine
from hearth.reading.journal import page_read
from hearth.tools.sets import listed

if TYPE_CHECKING:
    from hearth.engine.router import ScrapeResult

logger = logging.getLogger(__name__)


def failed_document(url: str, reason: str, block: BlockInfo | None = None) -> Document:
    return Document(
        url=url,
        final_url=url,
        status="error",
        error=reason,
        block=block,
        fetched_at=datetime.now(UTC),
    )


async def scrape_page(
    engine: ScrapeEngine, url: str, options: ScrapeOptions | None = None
) -> Document:
    try:
        return await engine.scrape(url, options)
    except EgressUnavailable as exc:
        return _route_failure(url, exc.route)
    except Exception as exc:
        logger.error(
            {"operation": "diagnostic", "event": "page_failed", "reason": type(exc).__name__}
        )
        return failed_document(url, f"{type(exc).__name__}: {exc}")


def _route_failure(url: str, route: str) -> Document:
    reason = str(EgressUnavailable(route))
    block = BlockInfo(
        kind="egress_unavailable",
        evidence=reason,
        suggestion="Check the required route and its credentials in config.toml.",
    )
    return RouteTrace(route, "").stamp(failed_document(url, reason, block))


def save_page(
    document: Document, path: Path, roots: Sequence[Path], *, overwrite: bool = False
) -> Document:
    if not document.ok:
        return document
    try:
        saved = save_document(document, path, roots, overwrite=overwrite)
        return document.model_copy(update={"saved_path": saved})
    except (OSError, ValueError) as exc:
        logger.error(
            {"operation": "diagnostic", "event": "page_write_failed", "reason": type(exc).__name__}
        )
        return document.model_copy(
            update={"status": "error", "error": f"File output failed: {exc}", "saved_path": None}
        )


def for_caller(document: Document) -> Document:
    """A job board's line names the call that reads the whole board as this caller can make
    it: the `offers` tool when its MCP session lists it, otherwise the command, and nothing
    when the offer kinds are not installed (engine/job_board_line.py)."""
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

    async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
        with page_read(url) as page:
            return page.returned(await self._scrape(url, options))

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
            kind, step = "unsupported_scheme", "Use an absolute http:// or https:// URL."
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
