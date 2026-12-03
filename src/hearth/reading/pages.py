"""Read and save individual pages through the scrape engine port."""

import logging
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from hearth.egress.context import RouteTrace
from hearth.egress.errors import EgressUnavailable
from hearth.models import BlockInfo, Document, ScrapeOptions
from hearth.output.render import save_document
from hearth.ports import ScrapeEngine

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
