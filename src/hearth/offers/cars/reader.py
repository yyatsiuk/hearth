"""Bind the car scheduler to Hearth's anonymous first-attempt reader."""

import asyncio
import re
import zipfile
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from typing import cast
from urllib.parse import urlsplit

from pydantic import ValidationError

from hearth.config import paths
from hearth.engine import Engine
from hearth.engine.result import ScrapeResult
from hearth.models import Document, ScrapeOptions
from hearth.offers.cars.contracts import CarQuery, Provider, ReadTarget
from hearth.offers.cars.marketplaces.structured import project
from hearth.offers.cars.official.common import record_query
from hearth.offers.cars.official.economy_catalog import CATALOG, prepare_catalog
from hearth.offers.cars.official.investigations import (
    ARCHIVE_URL,
    CATALOG_URL,
    cached_investigations,
    catalog_stamp,
    prepare_investigations,
)
from hearth.offers.cars.registry import require_providers
from hearth.offers.cars.scheduler import host_key
from hearth.offers.cars.source_reads import (
    REDIRECT_LEFT,
    REFUSED_REDIRECT,
    projection_query,
    wall_status,
)
from hearth.ports import ScrapeEngine
from hearth.request_context import original_public, request_scope
from hearth.text.links import clean_url
from hearth.tools.caller import arg, command, words

_OPTIONS = ScrapeOptions(fresh=True, fallback=False, browser_recovery=False, browser_http=False)
_ARCHIVE_FILENAME = re.compile(r"[0-9a-f]{24}\.bin")


def argument_error(error: ValidationError) -> str:
    """Show which selector to fix without returning supplied data or unknown key names."""
    issue = error.errors(include_input=False, include_url=False)[0]
    path = issue["loc"]
    if path and isinstance(path[0], str) and path[0] in CarQuery.model_fields:
        name = path[0]
        if command() == "offers" and name == "zip":
            return f"Use a five-digit {arg('destination')}."
        if command() == "offers" and name == "price_usd":
            return f"Check {arg('min_price')} and {arg('max_price')}."
        suffix = "".join(f"[{index + 1}]" for index in path[1:] if isinstance(index, int))
        return f"Check {arg(name)}{suffix}: {issue['msg']}."
    if issue["type"] == "value_error" and not path:
        # The model-level validators emit only known fields, topics and kinds.
        message = issue["msg"].removeprefix("Value error, ")
        if command() == "offers" and message == "radius_mi requires zip":
            return words("Set destination first.", "Set --destination before --radius-mi.")
        selectors = r"\b(?:radius_mi|zip|sort|topic|urls|vin|make|model|trim)\b"
        return re.sub(selectors, lambda m: arg(m[0]), message) + "."
    return "Use the documented car query arguments."


async def read_public(
    engine: ScrapeEngine,
    target: ReadTarget,
    provider: Provider,
    *,
    inventory: CarQuery | None = None,
) -> Document:
    if target.source != provider.key or not provider.matches(target.url):
        raise ValueError("Use a supported public car source page")
    refused: list[str] = []

    def redirect_allowed(url: str) -> bool:
        clean = clean_url(url)
        allowed = bool(
            clean
            and host_key(clean) == host_key(target.url)
            and urlsplit(clean).scheme == "https"
            and provider.matches(clean)
        )
        if clean and not allowed:
            refused.append(clean)
        return allowed

    with request_scope("scrape"), original_public(redirect_allowed):
        doc = await _scrape(engine, target, inventory)
    if refused and doc.error == REDIRECT_LEFT:
        # Classification needs to know where the refused redirect pointed (source_reads).
        doc = doc.model_copy(update={"meta": {**doc.meta, REFUSED_REDIRECT: refused[-1]}})
    return doc


async def _scrape(engine: ScrapeEngine, target: ReadTarget, inventory: CarQuery | None) -> Document:
    # The daemon facade and the direct Engine expose the same admitted snapshot.
    capture = getattr(engine, "inventory_artifact", None) or getattr(
        engine, "scrape_with_artifact", None
    )
    if inventory is not None and capture:
        artifact = await cast(
            Callable[[str, ScrapeOptions], Awaitable[ScrapeResult | None]], capture
        )(target.url, _OPTIONS)
        if artifact is not None:
            doc = artifact.document
            if artifact.snapshot and not wall_status(doc):
                return await asyncio.to_thread(project, inventory, target, doc, artifact.snapshot)
            return doc
    return await engine.scrape(target.url, _OPTIONS)


class PublicReader:
    """Per-query original reads plus the exact official investigation projection."""

    def __init__(
        self, engine: ScrapeEngine, query: CarQuery, *, families: tuple[Provider, ...]
    ) -> None:
        self._engine = engine
        self._query = query
        self._providers = {provider.key: provider for provider in families}
        self._catalog: Document | None = None

    async def __call__(self, target: ReadTarget) -> Document:
        provider = self._providers[target.source]
        if target.source == "nhtsa" and target.url == ARCHIVE_URL:
            return await self._archive(target, provider)
        if target.source == "epa" and target.url == CATALOG:
            started = datetime.now(UTC)
            doc = await read_public(self._engine, target, provider)
            if _current_archive(doc, paths().out_dir, started, url=CATALOG):
                try:
                    return await asyncio.to_thread(
                        prepare_catalog, doc, record_query(self._query, target)
                    )
                except (ValueError, OSError, zipfile.BadZipFile):
                    return doc.model_copy(update={"error": "EPA catalog could not be read."})
            return doc
        query = projection_query.get() or self._query
        inventory = (
            query
            if (
                target.role == "inventory"
                or (
                    target.role in {"subject", "detail"}
                    and (query.effective_topic in {"fair", "price"} or query.kind == "compare")
                )
            )
            else None
        )
        doc = await read_public(self._engine, target, provider, inventory=inventory)
        if target.source == "nhtsa" and target.url == CATALOG_URL and catalog_stamp(doc):
            self._catalog = doc
        return doc

    async def _archive(self, target: ReadTarget, provider: Provider) -> Document:
        root = paths().out_dir
        query = record_query(self._query, target)
        cancelled = Event()
        try:
            if retained := await asyncio.to_thread(
                cached_investigations,
                query,
                self._catalog,
                out_root=root,
                cancelled=cancelled,
            ):
                return retained
            started = datetime.now(UTC)
            doc = await read_public(self._engine, target, provider)
            if _current_archive(doc, root, started):
                prepared = await asyncio.to_thread(
                    prepare_investigations,
                    query,
                    doc,
                    out_root=root,
                    catalog=self._catalog,
                    cancelled=cancelled,
                )
                if prepared.ok:
                    return prepared
                doc = prepared
            if not wall_status(doc) and (
                retained := await asyncio.to_thread(
                    cached_investigations,
                    query,
                    self._catalog,
                    out_root=root,
                    allow_stale=True,
                    cancelled=cancelled,
                )
            ):
                return retained
            return doc
        finally:
            cancelled.set()


# The clock that stamps files moves in steps: 16 ms on Windows, up to 10 ms on Linux. A file
# saved within one step looks older than a moment read from the precise clock before it.
_FILE_CLOCK_S = 0.02


def _current_archive(
    doc: Document, root: Path, started: datetime, *, url: str = ARCHIVE_URL
) -> bool:
    if (
        doc.url != url
        or doc.final_url != url
        or doc.status != "unsupported"
        or doc.http_status != 200
        or doc.cached
        or not doc.block
        or doc.block.kind != "binary"
        or not doc.saved_path
        or doc.fetched_at < started
    ):
        return False
    path = Path(doc.saved_path)
    if path.parent != root or not _ARCHIVE_FILENAME.fullmatch(path.name):
        return False
    try:
        # The preparer independently checks ownership, regular file, digest and ZIP signature.
        return path.lstat().st_mtime >= started.timestamp() - _FILE_CLOCK_S
    except OSError:
        return False


async def eval_reader(target: ReadTarget) -> Document:
    """Read an evaluator-selected address with the same scope and no daemon wire additions."""
    families = require_providers()
    provider = next(p for p in families if p.key == target.source)
    async with Engine(passes=None) as engine:
        return await read_public(engine, target, provider)
