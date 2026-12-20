"""What one read gave: the page's postings, or the reason it gave none, as a coverage record."""

import logging
from typing import Literal

from hearth.engine.snapshot.page import PageSnapshot
from hearth.models import Document
from hearth.offers.cars.contracts import Coverage, ReadTarget
from hearth.offers.cars.read_limits import limit_note
from hearth.offers.cars.source_reads import REDIRECT_LEFT, wall_status
from hearth.offers.jobs.contracts import JobQuery
from hearth.offers.jobs.pages import Found, Page
from hearth.offers.jobs.sources import Source

log = logging.getLogger(__name__)
_Status = Literal["ok", "empty", "refused", "paywall", "not_found", "error"]
_JSON = frozenset(("greenhouse", "ashby", "lever", "smartrecruiters", "remoteok", "usajobs_api"))


def _coverage(
    target: ReadTarget,
    status: _Status,
    reason: str,
    doc: Document | None,
    total: int | None = None,
    action: str | None = None,
) -> Coverage:
    return Coverage(
        source=target.source,
        url=target.url,
        read_at=doc.fetched_at if doc else None,
        status=status,
        reason=reason,
        human_action=action
        or ("Open this public page in your browser." if status in {"refused", "paywall"} else None),
        source_total=total if total is not None and total >= 0 else None,
    )


def _failure(source: Source, target: ReadTarget, doc: Document) -> Coverage:
    code = f" (HTTP {doc.http_status})" if doc.http_status else ""
    if note := limit_note(doc):
        reason = doc.meta.get("remembered_refusal") or note.reason
        return _coverage(target, note.status, reason, doc, action=note.action)
    if wall := wall_status(doc):
        parts = [f"HTTP {doc.http_status}"] if doc.http_status else []
        if doc.block and doc.block.kind:
            parts.append(doc.block.kind.replace("_", " "))
        reason = doc.meta.get("remembered_refusal") or (", ".join(parts) or "refused this read")
        return _coverage(target, wall, reason, doc)
    if doc.status == "not_found":
        what = "No board for this employer here" if source.group == "board" else "Not found"
        return _coverage(target, "not_found", f"{what}{code}.", doc)
    if "size cap" in (doc.error or ""):
        # A board feed may be 24 MB (jobs/reader.py); a page 5 MB.
        cap = "24 MB" if source.group == "board" else "5 MB"
        return _coverage(target, "error", f"The feed is larger than the reader takes ({cap}).", doc)
    if doc.error == REDIRECT_LEFT:
        # Indeed's further pages redirect to its sign-in page (sites/indeed.py).
        return _coverage(target, "error", "The site sent this read to another address.", doc)
    detail = doc.block.kind if doc.block else doc.status
    return _coverage(target, "error", f"Read failed: {detail}{code}.", doc)


def outcome(
    q: JobQuery, source: Source, target: ReadTarget, doc: Document, snapshot: PageSnapshot | None
) -> tuple[Found | None, Coverage]:
    if not doc.ok or wall_status(doc):
        return None, _failure(source, target, doc)
    if source.key in _JSON and doc.content_type != "json":
        return None, _coverage(target, "error", "The feed did not answer with JSON.", doc)
    if source.key not in _JSON and snapshot is None:
        return None, _coverage(target, "error", "The page gave no snapshot to read.", doc)
    try:
        found = source.parse(Page(target, doc, snapshot), q)
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        log.warning("Job source %s did not parse (%s)", source.key, type(exc).__name__)
        return None, _coverage(target, "error", "The page's postings did not parse.", doc)
    return _read(source, target, doc, found)


def _read(
    source: Source, target: ReadTarget, doc: Document, found: Found
) -> tuple[Found | None, Coverage]:
    if not found.rows and source.group == "board" and not found.total:
        # An empty board feed is no board: SmartRecruiters answers 200 for any name.
        return None, _coverage(target, "not_found", "No board for this employer here.", doc)
    if not found.rows:
        return found, _coverage(target, "empty", "No postings on the page.", doc, found.total)
    reason = f"{len(found.rows)} postings read."
    return found, _coverage(target, "ok", reason, doc, found.total)
