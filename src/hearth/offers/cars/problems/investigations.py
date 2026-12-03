"""Fill missing vehicle-page counts from one dated official release across the requested years."""

import asyncio
import logging
from datetime import UTC, datetime
from threading import Event

from hearth.config import paths
from hearth.models import Document
from hearth.offers.cars.contracts import Batch, CarQuery, Coverage, Read, ReadTarget
from hearth.offers.cars.official.common import RecordSource
from hearth.offers.cars.official.investigations import (
    ARCHIVE_URL,
    CATALOG_URL,
    cached_investigations,
    catalog_stamp,
    parse_projection,
    prepare_investigations,
)
from hearth.offers.cars.problems.models import Year
from hearth.offers.cars.reader import _current_archive
from hearth.offers.cars.source_reads import wall_status

_LOG = logging.getLogger(__name__)
_KEY = "nhtsa_investigation_release"
# The standard PublicReader projects its archive onto its *original* single-year query.
# This binding reads the same original once for a span, using the same verified preparer.
RELEASE = RecordSource(
    _KEY, {CATALOG_URL, ARCHIVE_URL}.__contains__, lambda _: (), parse_projection
)


def _coverage(url: str, doc: Document | None, reason: str) -> Coverage:
    return Coverage(
        source=_KEY,
        url=url,
        read_at=doc.fetched_at if doc else None,
        status=(wall_status(doc) if doc else None) or "error",
        reason=reason,
    )


async def _read(read: Read, url: str) -> Document | None:
    try:
        async with asyncio.timeout(55):
            return await read(ReadTarget(source=_KEY, url=url, role="record"))
    except (OSError, ValueError, TimeoutError) as exc:
        _LOG.info("Public NHTSA release unavailable (%s)", type(exc).__name__)
        return None


def _apply(r: Year, parsed: Batch) -> Year:
    count = next(
        (c for row in parsed.rows for c in row.claims if c.field == "verified_actions_count"), None
    )
    updates: dict[str, object] = {"coverage": (*r.coverage, *parsed.coverage)}
    if count is not None and (count.value or r.recalls is not None or r.complaints is not None):
        updates.update(investigations=count.value, investigation_source=count.refs[0])
    return r.model_copy(update=updates)


async def fill_investigations(
    q: CarQuery, read: Read, years: tuple[Year, ...]
) -> tuple[tuple[Year, ...], tuple[Coverage, ...]]:
    missing = [r for r in years if r.investigations is None]
    if not missing:
        return years, ()
    catalog = await _read(read, CATALOG_URL)
    if catalog is None or wall_status(catalog) or not catalog_stamp(catalog):
        return years, (_coverage(CATALOG_URL, catalog, "No dated NHTSA investigation release."),)
    root = paths().out_dir
    target = ReadTarget(source="nhtsa", url=ARCHIVE_URL, role="record")
    stop = Event()
    fetched = False
    changed: dict[int, Year] = {}
    failures: tuple[Coverage, ...] = ()
    try:
        for r in missing:
            scoped = q.model_copy(update={"years": (r.year, r.year), "topic": "investigations"})
            projected = await asyncio.to_thread(
                cached_investigations, scoped, catalog, out_root=root, cancelled=stop
            )
            if projected is None:
                if fetched:
                    break
                fetched = True
                start = datetime.now(UTC)
                archive = await _read(read, ARCHIVE_URL)
                if (
                    archive is None
                    or wall_status(archive)
                    or not _current_archive(archive, root, start)
                ):
                    failures = (
                        _coverage(ARCHIVE_URL, archive, "No verified original investigation ZIP."),
                    )
                    break
                projected = await asyncio.to_thread(
                    prepare_investigations,
                    scoped,
                    archive,
                    catalog=catalog,
                    out_root=root,
                    cancelled=stop,
                )
            parsed = parse_projection(scoped, target, projected)
            changed[r.year] = _apply(r, parsed)
    finally:
        stop.set()
    return tuple(changed.get(r.year, r) for r in years), failures
