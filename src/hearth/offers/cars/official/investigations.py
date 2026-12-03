"""NHTSA investigation release ingestion and query-local evidence for the original binary route.

The reader checks cached_investigations against the catalog before downloading. If a refresh
fails, it can call the helper again with allow_stale=True. Pass a threading.Event to the
off-loop preparer and set it on request cancellation.
"""

import json
import logging
import sqlite3
import struct
import time
import zlib
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from threading import Event
from urllib.parse import unquote
from zipfile import BadZipFile
from zoneinfo import ZoneInfo

from hearth.models import Document
from hearth.offers.cars.contracts import Batch, CarQuery, ReadTarget, Row
from hearth.offers.cars.official import investigation_index as index
from hearth.offers.cars.official.common import batch, claim, ref, row
from hearth.offers.cars.official.investigation_archive import read_original
from hearth.offers.cars.official.safety import VEHICLE

ARCHIVE_URL = "https://static.nhtsa.gov/odi/ffdd/inv/FLAT_INV.zip"
LAYOUT_URL = "https://static.nhtsa.gov/odi/ffdd/inv/INV.txt"
CATALOG_URL = "https://www.nhtsa.gov/nhtsa-datasets-and-apis"
_DEADLINE_S = 30.0
_ERRORS = (
    OSError,
    ValueError,
    sqlite3.Error,
    BadZipFile,
    zlib.error,
    struct.error,
    NotImplementedError,
)
_LOG = logging.getLogger(__name__)


class _Prepared(Document):
    """Only the local preparer constructs this type. Page text cannot claim this provenance."""

    selector: index.Selector
    release: index.Release
    stale: bool
    actions: tuple[index.Action, ...]


def _direct(doc: Document, url: str) -> bool:
    return (
        doc.url == doc.final_url == url
        and doc.http_status == 200
        and doc.tier in ("direct", "browser")
        and doc.diagnostics.egress == "direct"
        and all(r == "direct" for r in doc.diagnostics.egress_routes)
        and doc.fetched_at.utcoffset() is not None
    )


def catalog_stamp(doc: Document) -> str | None:
    """ISO update time of the ZIP's own row in the official catalog, including Eastern offset."""
    if not _direct(doc, CATALOG_URL) or not doc.ok or doc.block or doc.cached:
        return None
    stamps: set[str] = set()
    header = False
    for line in doc.markdown.splitlines():
        if not line.strip().startswith("|"):
            header = False
            continue
        cells = [s.strip() for s in line.strip().strip("|").split("|")]
        if [cell.lower() for cell in cells] == ["path", "size", "updated"]:
            header = True
            continue
        if not header or len(cells) != 3:
            continue
        if cells[0].replace(r"\_", "_") != f"[FLAT_INV.zip]({ARCHIVE_URL})":
            continue
        try:
            dt = datetime.strptime(cells[2], "%m/%d/%Y %I:%M:%S %p ET")
        except ValueError:
            return None
        timestamp = dt.replace(tzinfo=ZoneInfo("America/New_York"))
        if timestamp > doc.fetched_at:
            return None
        stamps.add(timestamp.isoformat())
    return stamps.pop() if len(stamps) == 1 else None


def _selector(q: CarQuery) -> index.Selector:
    if q.kind != "facts" or q.effective_topic != "investigations" or q.vin:
        raise ValueError("a model-year investigation query is required")
    urls = {
        (unquote(m[2]).upper(), unquote(m[3]).upper(), int(m[1]))
        for url in q.urls or ()
        if (m := VEHICLE.fullmatch(url))
    }
    if len(urls) == 1:
        make, model, year = urls.pop()
        if (
            (q.make and q.make.upper() != make)
            or (q.model and q.model.upper() != model)
            or (q.years and q.years != (year, year))
        ):
            raise ValueError("the model selector conflicts with the supplied vehicle URL")
        return make, model, year
    if not urls and q.make and q.model and q.years and q.years[0] and q.years[0] == q.years[1]:
        return q.make.upper(), q.model.upper(), q.years[0]
    raise ValueError("supply one model year, make and model or a matching NHTSA vehicle URL")


def _budget(cancelled: Event | None) -> Callable[[], None]:
    end = time.monotonic() + _DEADLINE_S

    def check() -> None:
        if (cancelled and cancelled.is_set()) or time.monotonic() >= end:
            raise TimeoutError("investigation processing cancelled or timed out")

    return check


def _project(
    selector: index.Selector,
    release: index.Release,
    actions: tuple[index.Action, ...],
    *,
    stale: bool,
    cached: bool,
) -> Document:
    title = "NHTSA publisher ZIP, local projection"
    if release.stamp:
        title += f", release {release.stamp.date()}"
    if stale:
        title = "STALE after refresh failure: " + title
    return _Prepared(
        url=ARCHIVE_URL,
        final_url=ARCHIVE_URL,
        http_status=200,
        status="ok",
        tier="browser" if release.tier == "browser" else "direct",
        content_type="json",
        fetched_at=release.fetched_at,
        cached=cached,
        title=title,
        markdown=json.dumps([action.model_dump() for action in actions], ensure_ascii=False),
        selector=selector,
        release=release,
        stale=stale,
        actions=actions,
    )


def prepare_investigations(
    q: CarQuery,
    doc: Document,
    *,
    out_root: Path,
    catalog: Document | None = None,
    cancelled: Event | None = None,
) -> Document:
    """Validate the saved original and publish its complete index. No network or extraction."""
    if not (
        _direct(doc, ARCHIVE_URL)
        and doc.status == "unsupported"
        and not doc.cached
        and doc.block
        and doc.block.kind == "binary"
        and doc.saved_path
    ):
        return doc.model_copy(
            update={"error": "Expected a fresh HTTP 200 binary from the NHTSA archive."}
        )
    try:
        check = _budget(cancelled)
        check()
        selector = _selector(q)
        stamp = catalog_stamp(catalog) if catalog else None
        if catalog is not None and stamp is None:
            raise ValueError("catalog has no verified update stamp for the investigation archive")
        release_at = datetime.fromisoformat(stamp) if stamp else None
        if release_at and release_at > doc.fetched_at:
            raise ValueError("catalog release is newer than the saved archive read")
        digest, data = read_original(doc.saved_path, out_root)
        release = index.Release(
            digest=digest,
            fetched_at=doc.fetched_at,
            tier=doc.tier,
            stamp=release_at,
        )
        actions = index.build(index.runtime(out_root), release, data, selector, check)
        return _project(selector, release, actions, stale=False, cached=False)
    except _ERRORS as exc:
        _LOG.info("NHTSA investigation preparation failed (%s)", type(exc).__name__)
        detail = (
            str(exc) if type(exc) in (ValueError, TimeoutError) else "invalid or unreadable release"
        )
        return doc.model_copy(update={"error": f"NHTSA investigation archive: {detail}."})


def cached_investigations(
    q: CarQuery,
    catalog: Document | None,
    *,
    out_root: Path,
    allow_stale: bool = False,
    cancelled: Event | None = None,
) -> Document | None:
    """Reuse the exact catalog release. Call with allow_stale only after a failed refresh."""
    stamp = catalog_stamp(catalog) if catalog is not None else None
    if not stamp and not allow_stale:
        return None
    try:
        selector = _selector(q)
        hit = index.load(index.runtime(out_root), selector, _budget(cancelled))
        if hit is None:
            return None
        release, actions = hit
        if release.stamp is None:
            return None  # No verified publisher date with which to label a retained release.
        stale = release.stamp.isoformat() != stamp
        if stale and not allow_stale:
            return None
        return _project(selector, release, actions, stale=stale, cached=True)
    except _ERRORS as exc:
        _LOG.info("NHTSA investigation index unavailable (%s)", type(exc).__name__)
        return None


def _case_row(action: index.Action, doc: _Prepared, target: ReadTarget, note: str) -> Row:
    make, model, year = doc.selector
    where = f"FLAT_INV.txt: {make} / {model} / {year}; {action.action_id}: ODATE/CDATE/SUBJECT"
    source = ref(target, doc, where, doc.release.stamp.date() if doc.release.stamp else None)
    values: list[tuple[str, str | int | None]] = [
        ("subject", action.subject),
        ("opened_on", action.opened_on),
        ("closed_on", action.closed_on),
        ("year", year),
        ("make", make),
        ("model", model),
    ]
    return row(
        source,
        f"investigation/{action.action_id}",
        (
            claim(
                source,
                "action_id",
                action.action_id,
                qualifier=note if action.closed_on else f"{note}; no close date in this release",
            ),
            *(claim(source, k, v) for k, v in values if v is not None and v != ""),
        ),
    )


def _rows(doc: _Prepared, target: ReadTarget, note: str) -> tuple[Row, ...]:
    make, model, year = doc.selector
    where = f"FLAT_INV.txt: MAKE={make}, MODEL={model}, model year={year}; distinct field 1"
    source = ref(target, doc, where, doc.release.stamp.date() if doc.release.stamp else None)
    count = claim(source, "verified_actions_count", len(doc.actions), "count", note)
    cases = tuple(_case_row(action, doc, target, note) for action in doc.actions)
    if cases:
        first = cases[0].model_copy(update={"claims": (*cases[0].claims, count)})
        return (first, *cases[1:])
    return (
        row(
            source,
            f"investigations/{make}/{model}/{year}",
            (
                count,
                claim(source, "year", year),
                claim(source, "make", make),
                claim(source, "model", model),
            ),
        ),
    )


def parse_projection(q: CarQuery, target: ReadTarget, doc: Document) -> Batch:
    """Pure parser accepts only local projections bound to this selector and the archive target."""
    try:
        selector = _selector(q)
    except ValueError:
        selector = None
    if (
        not isinstance(doc, _Prepared)
        or not doc.ok
        or doc.selector != selector
        or target.url != ARCHIVE_URL
        or target.source != "nhtsa"
    ):
        return batch(
            target,
            doc,
            status="unsupported",
            reason="No validated NHTSA archive projection for this year/make/model.",
        )
    stamp = doc.release.stamp.date().isoformat() if doc.release.stamp else "unknown"
    note = f"publisher ZIP, local projection ({doc.tier}/direct, HTTP 200 unsupported binary)"
    note += f"; release {stamp}"
    if doc.stale:
        note = "STALE after refresh failure: " + note
    return batch(
        target,
        doc,
        _rows(doc, target, note),
        status="partial" if doc.stale else "ok",
        total=len(doc.actions),
        reason=f"{len(doc.actions)} distinct matching actions; {note}.",
    )
