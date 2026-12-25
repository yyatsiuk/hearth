"""Read and save individual pages through the scrape engine port."""

import logging
import re
import traceback
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from hearth.egress.context import RouteTrace
from hearth.egress.errors import EgressUnavailable
from hearth.models import BlockInfo, Document, ScrapeOptions
from hearth.output.files import save_document
from hearth.ports import ScrapeEngine

logger = logging.getLogger(__name__)
_LONE_SURROGATE = re.compile("[\ud800-\udfff]")


def log_page_error(event: str, error: Exception) -> str:
    """Log an unexpected error's type and where it was raised, never its text; return the type."""
    kind = type(error).__name__
    at = ""
    for frame, line in traceback.walk_tb(error.__traceback__):
        at = f"{frame.f_globals.get('__name__', '')}:{line}"
    logger.error({"operation": "diagnostic", "event": event, "reason": kind, "at": at})
    return kind


def unexpected_failure(url: str, error: Exception) -> Document:
    kind = log_page_error("page_failed", error)
    return failed_document(url, f"The read failed unexpectedly ({kind}).")


def encodable(document: Document) -> Document:
    """Half of a surrogate pair cannot be sent or written, and would fail a whole reply."""
    try:
        document.model_dump_json()
    except ValueError:
        return Document.model_validate(_without_surrogates(document.model_dump()))
    return document


def _without_surrogates(value: object) -> object:
    if isinstance(value, str):
        return _LONE_SURROGATE.sub("\ufffd", value)
    if isinstance(value, dict):
        return {_without_surrogates(key): _without_surrogates(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return type(value)(_without_surrogates(item) for item in value)
    return value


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
        return unexpected_failure(url, exc)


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
