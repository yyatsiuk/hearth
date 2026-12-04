"""Reading a runtime's release data: its file, Kubernetes' second file, and the record.

docs/DESIGN.md section 10, Publisher records named by the question. `evidence` reads the data
file as one of its pages (early_reads.py turns that reading into the record); `changes go`
reads the same files (daemon/scrape_call.py). A file that fails to read or holds no stable release
gives a failed reading with the reason, never a record built from a part of it.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
from datetime import UTC, datetime
from pathlib import Path

import yaml

from hearth.changes.runtime_releases import SPECS, RuntimeRecord, parse, render
from hearth.models import BlockInfo, DocStats, Document, Frozen, ScrapeOptions
from hearth.ports import ScrapeEngine

log = logging.getLogger(__name__)

_BY_URL = {spec.data: key for key, spec in SPECS.items()}
# How old a cached copy of a release file may be: an hour. The engine keeps a JSON or text
# file seven days, but a release makes "latest" stale at once; projects release a few times
# a month, so an hour shows a new release the same hour and still answers an agent's
# repeated questions from the cache. Each read costs 0.1-0.7 s (2026-11-27).
LIFETIME_S = 3600
# A data file read as the page of a project whose shape has changed fails this way.
_SHAPES = (ValueError, KeyError, TypeError, AttributeError, IndexError, yaml.YAMLError)


class RuntimeReport(Frozen):
    """What `changes <runtime>` returns; `record` is None when `error` says why."""

    name: str
    record: RuntimeRecord | None = None
    read_at: str = ""
    sources: tuple[str, ...] = ()
    error: str | None = None

    def text(self, lts: bool = False) -> str:
        if self.record is None:
            return f"Release data: {self.name} · Error: {self.error}"
        return render(self.record, self.read_at, self.sources, lts)


def runtime_key(url: str) -> str | None:
    """The project whose release data this address is; None for any other address."""
    return _BY_URL.get(url)


def companion(engine: ScrapeEngine, key: str, options: ScrapeOptions) -> asyncio.Task[Document]:
    """The companion file's read (Kubernetes' schedule, on another host), begun beside the
    data file's. It runs in a fresh context: it is not the page's stand-in or slot."""
    url = SPECS[key].companion
    return asyncio.create_task(engine.scrape(url, options), context=contextvars.Context())


async def report(
    key: str, document: Document, second: asyncio.Task[Document] | None, asked: str = ""
) -> RuntimeReport:
    """The record from the data file's reading and its companion's (when there is one)."""
    spec = SPECS[key]
    other, sources = "", [spec.data]
    if second is not None:
        try:
            read = await second
        except Exception:  # the record stands without its companion
            log.warning("Runtime record %s: companion read failed", key, exc_info=True)
        else:
            if read.ok:
                other = read.markdown
                sources.append(spec.companion)
    text = _text(document)
    if not text:
        reason = document.error or (document.block.evidence if document.block else document.status)
        return RuntimeReport(name=key, error=f"{spec.data} was not read: {reason}")
    try:
        record = parse(key, text, other, asked)
    except _SHAPES as exc:
        log.warning("Runtime record %s: data not readable (%s)", key, type(exc).__name__)
        error = f"{spec.data} holds no stable {spec.label} release hearth can read"
        return RuntimeReport(name=key, error=error)
    return RuntimeReport(
        name=key, record=record, read_at=_at(document.fetched_at), sources=tuple(sources)
    )


async def read(engine: ScrapeEngine, key: str, timeout_s: float = 30) -> RuntimeReport:
    """`changes go`: the data file (and Kubernetes' second file, read beside it)."""
    options = ScrapeOptions(timeout_s=timeout_s, fallback=False, max_age_s=LIFETIME_S)
    second = companion(engine, key, options) if SPECS[key].companion else None
    try:
        document = await engine.scrape(SPECS[key].data, options)
    except BaseException:
        if second is not None:
            second.cancel()
        raise
    return await report(key, document, second)


def as_document(document: Document, found: RuntimeReport, lts: bool = False) -> Document:
    """The data file's reading replaced by its record, or by a failure that says why."""
    if found.record is None:
        error = found.error or "no record"
        block = BlockInfo(kind="record", evidence=error, suggestion="Read the project's own page.")
        return document.model_copy(
            update={"status": "error", "markdown": "", "error": error, "block": block}
        )
    text = found.text(lts)
    return document.model_copy(
        update={
            "status": "ok",
            "markdown": text,
            "content_type": "text",
            "title": f"{found.record.spec.label} releases",
            "block": None,
            "saved_path": None,
            # Counted here: engine.documents would load the browser modules into the
            # tool catalogue (test_client_start.py).
            "stats": DocStats(words=len(text.split()), chars=len(text)),
        }
    )


def _text(document: Document) -> str:
    if document.ok and document.markdown:
        return document.markdown
    # Rust's channel file (TOML) arrives as a saved binary; only its text is read.
    if document.status == "unsupported" and document.saved_path:
        try:
            return Path(document.saved_path).read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            log.warning("Runtime record: saved file not readable (%s)", type(exc).__name__)
    return ""


def _at(when: datetime) -> str:
    return when.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")
