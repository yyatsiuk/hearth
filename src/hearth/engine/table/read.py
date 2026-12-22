"""Spool a focused table within the normal direct reader's admission and deadline."""

import asyncio
import json
import secrets
import time
from collections.abc import Iterator
from contextlib import AsyncExitStack, ExitStack, aclosing, contextmanager, nullcontext, suppress
from contextvars import ContextVar
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import httpx
import psutil

from hearth.cache.open_pages import OpenPages
from hearth.config import CacheSettings, hearth_home
from hearth.config.child import child_context
from hearth.engine.adapters.registries import record_address
from hearth.engine.detect.verdict import detect
from hearth.engine.direct import client as direct
from hearth.engine.direct.client import BodyTooLarge, DirectClient, RawResource, content_kind
from hearth.engine.direct.inflate import body_encoding
from hearth.engine.direct.resources import from_raw
from hearth.engine.document.assemble import stats
from hearth.engine.table.archive import GZIP_MAGIC, data_zip, size_text, zip_kind
from hearth.engine.table.delimited import PLAIN, Declared, declaration, delimited_type
from hearth.engine.table.errors import (
    TRANSFER_LIMIT,
    refused_download,
    size_failure,
    table_failure,
)
from hearth.engine.table.preview import preview_lead
from hearth.engine.table.saved import saved_summary
from hearth.engine.table.store import TableSource, TableStore
from hearth.models import Document, ScrapeOptions
from hearth.ports import Gatekeeper
from hearth.reading.focus import (
    TABLE_RESULT_LIMIT,
    TABLE_SCRAPE_LIMIT,
    Export,
    Focus,
    current_focus,
    table_export,
    table_preview,
    table_url,
)
from hearth.reading.request_budget import current_budget, request_deadline
from hearth.system.spawn import python_executable
from hearth.worker_process import scratch_directory

__all__ = [
    "TRANSFER_LIMIT",
    "export_files",
    "export_rows_to_file",
    "fetch_table",
    "needs_source",
    "refused_download",
    "size_failure",
    "table_failure",
]

# Media types a data file arrives under besides the ones that name CSV or TSV (delimited.py).
_GENERIC_TYPES = {
    "",
    "text/plain",
    "application/octet-stream",
    "application/vnd.ms-excel",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/zip",
    "application/x-zip",
    "application/x-zip-compressed",
    "application/gzip",
    "application/x-gzip",
    # Generic download labels. The Labor Department serves its 66.2 MB childcare archive
    # as binary/octet-stream (2026-11-30); the first bytes still decide the cap below.
    "binary/octet-stream",
    "application/binary",
    "application/download",
    "application/x-download",
    "application/force-download",
}


def _table_type(mime: str) -> bool:
    # One list of CSV and TSV types serves this route and the inline one (delimited.py); it
    # includes SDMX services' application/vnd.sdmx.data+csv (OECD, 2026-11-30).
    return mime in _GENERIC_TYPES or delimited_type(mime)


def _too_large(size: int | None) -> BodyTooLarge:
    cap = TRANSFER_LIMIT
    found = (
        f"the file is {size_text(size)} ({size:,} bytes)"
        if size is not None
        else f"more than {size_text(cap)} arrived"
    )
    return BodyTooLarge(
        f"Table exceeds size cap of {cap} bytes: {found}, and a row query reads data files "
        f"up to {size_text(cap)}"
    )


class _TableDownload(DirectClient):
    """Borrow the direct reader's connection pool and feedback, changing only body storage."""

    def __init__(self, source: DirectClient, path: Path, *, focused: bool, whole: bool) -> None:
        self.gate, self.client = source.gate, source.client
        self._data_only = False
        self._public_html = False
        self.path = path
        self.focused = focused
        # A whole read that may answer with the file's columns instead of its bytes.
        self.streams = focused or whole
        self.hops: list[str] = []
        self.prefix_only = False

    def check_peer(self, response: httpx.Response) -> None:
        super().check_peer(response)
        self.hops.append(str(response.url))

    async def _body(self, response: httpx.Response, max_bytes: int | None) -> bytes:
        mime = response.headers.get("content-type", "").partition(";")[0].strip().lower()
        if not self.streams or response.status_code != 200 or not _table_type(mime):
            return await super()._body(response, max_bytes)
        # A gzip or deflate body is written decoded, under the same caps (engine/direct/inflate.py);
        # its Content-Length counts the bytes on the wire, not the file's size.
        wire = response.headers.get("content-length", "")
        size = wire if body_encoding(response.headers) == "identity" else ""
        if wire.isdecimal() and int(wire) > TRANSFER_LIMIT:
            raise _too_large(int(size) if size.isdecimal() else None)
        prefix = b""
        cap = TRANSFER_LIMIT
        async with aclosing(direct.decoded(response, TRANSFER_LIMIT)) as stream:
            with self.path.open("wb") as output:
                async for chunk in stream:
                    if not prefix:
                        prefix = chunk
                        zipped = chunk.startswith(b"PK\x03\x04")
                        packed = zipped or chunk.startswith(GZIP_MAGIC)
                        # A mislabelled web page, a non-table or an archive of something else
                        # keeps its ordinary cap.
                        if (
                            content_kind(chunk, mime) in {"html", "pdf"}
                            or (not packed and b"\0" in chunk)
                            or (zipped and not data_zip(chunk))
                        ):
                            cap = direct.TEXT_CAP
                    if output.tell() + len(chunk) > cap:
                        if cap == TRANSFER_LIMIT:
                            raise _too_large(int(size) if size.isdecimal() else None)
                        raise BodyTooLarge(f"Response exceeds size cap of {cap} bytes")
                    output.write(chunk)
        if self.path.stat().st_size <= direct.TEXT_CAP:
            return self.path.read_bytes()
        self.prefix_only = True
        return prefix


async def _worker(
    path: Path,
    focus: Focus,
    encoding: str,
    deadline: float,
    *,
    export: tuple[str, str] | None = None,
    can_export: bool = True,
    declared: Declared = PLAIN,
) -> str:
    if export is not None:
        target = Path(export[0]).absolute()  # noqa: ASYNC240 - keep the caller's relative target
        export = (str(target), export[1])
    # Pass the question over stdin. The only path the child receives is daemon-generated.
    process = await asyncio.create_subprocess_exec(
        python_executable(),
        "-P",
        "-m",
        "hearth.engine.table.scan",
        str(path.absolute()),  # noqa: ASYNC240 - anchors a path before changing child cwd
        **child_context(),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    # The worker stops itself shortly before the deadline and reports what it has found.
    budget = max(0.0, deadline - asyncio.get_running_loop().time() - 2.0)
    limit = (
        min(focus.rows, TABLE_SCRAPE_LIMIT) if focus.rows else min(focus.limit, TABLE_RESULT_LIMIT)
    )
    payload = json.dumps(
        [
            focus.query,
            limit,
            encoding,
            budget,
            focus.start,
            export,
            can_export,
            [declared.delimiter, declared.header],
        ]
    ).encode()
    communication = asyncio.create_task(process.communicate(payload))
    try:
        async with asyncio.timeout_at(deadline):
            # A fast exit can precede the first RSS sample; its reply is still in the pipe.
            with suppress(psutil.NoSuchProcess):
                child = psutil.Process(process.pid)
                while not communication.done():
                    await asyncio.wait({communication}, timeout=0.1)
                    if not communication.done() and child.memory_info().rss > 256 * 1024**2:
                        raise ValueError("Table parser exceeded 256 MiB of memory")
            body, _ = await asyncio.shield(communication)
    finally:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
        await asyncio.gather(communication, return_exceptions=True)
        await process.wait()
    if process.returncode:
        raise ValueError("Table is unreadable or exceeds the parser limits")
    return body.decode()


def _source(raw: RawResource, downloader: _TableDownload) -> TableSource | Document | None:
    mime = raw.headers.get("content-type", "")
    zipped = raw.body.startswith(b"PK\x03\x04")
    if raw.status != 200:
        return None
    if zipped:
        if not downloader.path.exists():
            downloader.path.write_bytes(raw.body)
        if (kind := zip_kind(downloader.path)) is None:
            return None
    elif raw.body.startswith(GZIP_MAGIC):
        # The address names a gzipped CSV; the scan says so if it holds something else.
        if not _table_type(mime.partition(";")[0].strip().lower()):
            return None
        zipped, kind = True, "gzip"
    else:
        supported = _table_type(mime.partition(";")[0].strip().lower())
        text_file = (
            raw.body
            and b"\0" not in raw.body
            and content_kind(raw.body, mime) not in {"html", "pdf"}
        )
        if not supported or not text_file:
            return None
        kind = "text"
    text = "" if zipped else raw.body.decode(errors="replace")
    verdict = detect(raw.status, raw.headers, raw.final_url, "", text, "", requested_url=raw.url)
    if verdict.status != "ok":
        return Document(
            url=raw.url,
            final_url=raw.final_url,
            status=verdict.status,
            tier="direct",
            http_status=raw.status,
            fetched_at=raw.fetched_at,
            block=verdict.block,
        )
    encoding = httpx.Response(200, headers={"content-type": mime}).charset_encoding or "utf-8-sig"
    declared = declaration(
        mime, raw.headers.get("content-disposition", ""), urlsplit(raw.final_url).path
    )
    return TableSource(
        final_url=raw.final_url,
        hops=tuple(downloader.hops),
        fetched_at=raw.fetched_at,
        encoding=encoding,
        mime=mime,
        kind=kind,
        delimiter=declared.delimiter,
        header=declared.header,
    )


# Where the file came from: the site, the stored source, or the copy held for this client.
type _Origin = Literal["download", "store", "open"]


async def _source_or_reply(
    store: TableStore,
    downloader: _TableDownload,
    url: str,
    options: ScrapeOptions,
    held: OpenPages | None,
) -> tuple[TableSource, _Origin] | RawResource | Document:
    started = time.time()
    async with store.downloading():
        stored = await store.pin(downloader.path, options, started)
        if stored is not None:
            await stored.check_hops(downloader.gate)
            return stored, "store"
        if (
            held
            and not options.fresh
            and (page := held.file(store.key, TableSource, options.max_age_s))
        ):
            opened, body = page
            await opened.check_hops(downloader.gate)
            # The scan reads a file: the call's own scratch one, as after a download.
            await asyncio.to_thread(downloader.path.write_bytes, body)
            return opened, "open"
        raw = await downloader.fetch(url, timeout=options.budget_s)
        source = await asyncio.to_thread(_source, raw, downloader)
        if not isinstance(source, TableSource):
            return source if downloader.focused and source is not None else raw
        if not downloader.path.exists():
            downloader.path.write_bytes(raw.body)
        # A response marked no-store is read for this call and kept nowhere (RFC 9111 5.2.2.5).
        if raw.storable:
            await store.publish(downloader.path, source)
        # A whole read of a file within the inline cap keeps the ordinary reader and cache.
        kept = downloader.focused or downloader.prefix_only or source.kind in {"zip", "gzip"}
        if not kept or source.kind == "other_office":
            return raw
        size = downloader.path.stat().st_size
        if held and not raw.storable and size <= held.settings.open_pages_bytes:
            body = await asyncio.to_thread(downloader.path.read_bytes)
            held.hold_file(url, store.key, source, body, source.fetched_at)
        return source, "download"


def _whole(
    url: str, path: Path, source: TableSource, stored: bool, marks: dict[str, str]
) -> Document:
    if path.stat().st_size > direct.TEXT_CAP:
        raise BodyTooLarge(f"Response exceeds size cap of {direct.TEXT_CAP} bytes")
    raw = RawResource(
        url,
        source.final_url,
        200,
        {"content-type": source.mime},
        path.read_bytes(),
        source.fetched_at,
    )
    document = from_raw(raw)
    if document is None:
        raise ValueError("Expected a retained data file")
    update = {"cached": stored, "tier": "cache" if stored else "direct"}
    return document.model_copy(update={**update, "meta": {**document.meta, **marks}})


def _lookup(url: str, source: TableSource, stored: bool, markdown: str, **meta: str) -> Document:
    return Document(
        url=url,
        final_url=source.final_url,
        status="ok",
        tier="cache" if stored else "direct",
        http_status=200,
        fetched_at=source.fetched_at,
        content_type="office" if source.kind == "office" else "text",
        markdown=markdown,
        stats=stats(markdown),
        cached=stored,
        meta={"focused_read": "true", "table_lookup": "true", **meta},
    )


def _scan_deadline(focus: Focus, options: ScrapeOptions, deadline: float) -> float:
    if (budget := current_budget.get()) is not None:
        # The scan window still respects an explicit hard deadline.
        budget.extend_to(options.budget_s)
    scan_deadline = request_deadline(deadline)
    return min(scan_deadline, focus.deadline) if focus.deadline is not None else scan_deadline


async def fetch_table(  # noqa: PLR0913 - the resources a data file is read with
    source: DirectClient,
    url: str,
    focus: Focus | None,
    options: ScrapeOptions,
    deadline: float,
    cache: CacheSettings | None = None,
    *,
    slots: asyncio.Semaphore | None = None,
    held: OpenPages | None = None,
) -> RawResource | Document:
    if not table_url(url):
        return await source.fetch(url, timeout=options.budget_s)
    store = TableStore(url, cache or CacheSettings())
    root = hearth_home() / "run" / "tables"
    root.mkdir(parents=True, exist_ok=True)
    whole = focus is None and table_preview.get()
    export = table_export.get() if focus is None else None
    async with AsyncExitStack() as stack:
        if slots is not None and (focus is not None or whole or export is not None):
            budget = current_budget.get()
            with budget.reader_queue() if budget else nullcontext():
                await stack.enter_async_context(slots)
        path = stack.enter_context(scratch_directory(root)) / "input"
        reads_rows = focus is not None or export is not None
        downloader = _TableDownload(source, path, focused=reads_rows, whole=whole)
        entry = await _source_or_reply(store, downloader, url, options, held)
        if isinstance(entry, (Document, RawResource)):
            return entry
        resource, origin = entry
        stored = origin != "download"
        marks = {"open_page": "true"} if origin == "open" else {}
        if export is not None and resource.kind != "other_office":
            deadline = _scan_deadline(Focus(export.query, 0), options, deadline)
            summary, target = await export_rows_to_file(
                path, resource.encoding, export, deadline, resource.declared
            )
            marks = {**marks, "table_export": str(target), "saved_summary": summary}
            return _lookup(url, resource, stored, summary, **marks)
        large = path.stat().st_size > direct.TEXT_CAP
        packed = resource.kind in {"zip", "gzip"}
        if whole and resource.kind != "other_office" and (large or packed):
            ask = Focus("", TABLE_RESULT_LIMIT)
            scan_by = _scan_deadline(ask, options, deadline)
            body = await _worker(path, ask, resource.encoding, scan_by, declared=resource.declared)
            lead = preview_lead(path, TRANSFER_LIMIT)
            marks = {**marks, "table_preview": "true"}
            return _lookup(url, resource, stored, f"{lead}\n{body}", **marks)
        if focus is None or resource.kind == "other_office":
            return await asyncio.to_thread(_whole, url, path, resource, stored, marks)
        result = await _worker(
            path,
            focus,
            resource.encoding,
            _scan_deadline(focus, options, deadline),
            declared=resource.declared,
        )
        return _lookup(url, resource, stored, result, **marks)


async def needs_source(
    document: Document, url: str, settings: CacheSettings, gate: Gatekeeper
) -> bool:
    focus = current_focus.get()
    if table_url(url) and table_export.get() is not None:
        return True  # a save writes the file's rows, never a cached reading of it
    if table_url(url):
        source = await TableStore(url, settings).since(document.fetched_at)
        # A fresh table download supersedes any older rendered response, including a cached 404.
        if source and source.fetched_at > document.fetched_at:
            return True
        if document.ok and document.content_type in {"text", "office"}:
            if source is None:
                return True
            await source.check_hops(gate)
            return focus is not None and source.kind != "other_office"
    return (
        document.ok
        and focus is not None
        and document.content_type == "adapter"
        and bool(
            document.meta.get("native_record")
            or record_address(url)
            or urlsplit(url).path.lower().endswith(".json")
        )
    )


_export_files: ContextVar[ExitStack | None] = ContextVar("hearth_export_files", default=None)


@contextmanager
def export_files() -> Iterator[None]:
    """Own this request's exports even if the engine discards the document naming them."""
    with ExitStack() as files:
        token = _export_files.set(files)
        try:
            yield
        finally:
            _export_files.reset(token)


async def export_rows_to_file(
    path: Path, encoding: str, export: Export, deadline: float, declared: Declared = PLAIN
) -> tuple[str, Path]:
    """Every row a save asks for, written by the worker to a file the daemon then copies."""
    root = hearth_home() / "run" / "exports"
    root.mkdir(parents=True, exist_ok=True)
    target = root / f"{secrets.token_hex(8)}.{'csv' if export.format == 'csv' else 'md'}"
    ask = Focus(export.query, TABLE_SCRAPE_LIMIT)
    try:
        written = await _worker(
            path, ask, encoding, deadline, export=(str(target), export.format), declared=declared
        )
        summary = saved_summary(json.loads(written))
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    if files := _export_files.get():
        files.callback(target.unlink, missing_ok=True)
    return summary, target
