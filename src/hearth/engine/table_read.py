"""Spool a focused table within the normal direct reader's admission and deadline."""

import asyncio
import json
import sys
import tempfile
import time
from contextlib import AsyncExitStack, nullcontext, suppress
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import httpx
import psutil

from hearth.config import CacheSettings, hearth_home
from hearth.engine import direct
from hearth.engine.detect import detect
from hearth.engine.direct import BodyTooLarge, DirectClient, RawResource, content_kind
from hearth.engine.documents import stats
from hearth.engine.office import office_kind
from hearth.engine.resources import from_raw
from hearth.engine.table_store import TableSource, TableStore
from hearth.models import BlockInfo, Document, ScrapeOptions
from hearth.ports import Gatekeeper
from hearth.read_focus import TABLE_RESULT_LIMIT, Focus, current_focus, table_url
from hearth.request_budget import current_budget, request_deadline
from hearth.request_context import current_job

TRANSFER_LIMIT = 96 * 1024**2

_TABLE_TYPES = {
    "",
    "text/plain",
    "text/csv",
    "application/csv",
    "application/octet-stream",
    "application/vnd.ms-excel",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}


def table_failure(url: str, error: str) -> BlockInfo | None:
    if not table_url(url):
        return None
    if error.startswith(("Table exceeds size cap", "Response exceeds size cap")):
        step = "Use a smaller file or a publisher-provided subset."
        if error.startswith("Response exceeds size cap") and current_focus.get() is None:
            step = (
                "For matching rows, pass query with row values and an exact column name."
                if current_job.get() == "batch"
                else "For matching rows, omit save_to and section. Use row values and an "
                "exact column name in query."
            )
        return BlockInfo(kind="size_limit", evidence=error, suggestion=step)
    if error == "Encoded HTTP responses are refused":
        return BlockInfo(
            kind="table_encoding",
            evidence=error,
            suggestion="Use an unencoded CSV or XLSX download.",
        )
    if error.startswith(("Table parser exceeded", "Table is unreadable")):
        return BlockInfo(
            kind="table_format",
            evidence=error,
            suggestion="Check the file format or use a smaller export.",
        )
    return None


class _TableDownload(DirectClient):
    """Borrow the direct reader's connection pool and feedback, changing only body storage."""

    def __init__(self, source: DirectClient, path: Path, *, focused: bool) -> None:
        self.gate, self.client = source.gate, source.client
        self._data_only = False
        self._public_html = False
        self.path = path
        self.focused = focused
        self.hops: list[str] = []
        self.prefix_only = False

    def check_peer(self, response: httpx.Response) -> None:
        super().check_peer(response)
        self.hops.append(str(response.url))

    async def _body(self, response: httpx.Response, max_bytes: int | None) -> bytes:
        mime = response.headers.get("content-type", "").partition(";")[0].strip().lower()
        if not self.focused or response.status_code != 200 or mime not in _TABLE_TYPES:
            return await super()._body(response, max_bytes)
        if response.headers.get("content-encoding", "identity").lower().strip() != "identity":
            raise httpx.DecodingError("Encoded HTTP responses are refused")
        size = response.headers.get("content-length", "")
        if size.isdecimal() and int(size) > TRANSFER_LIMIT:
            raise BodyTooLarge(f"Table exceeds size cap of {TRANSFER_LIMIT} bytes")
        stream = response.aiter_bytes if response.is_stream_consumed else response.aiter_raw
        prefix = b""
        cap = TRANSFER_LIMIT
        with self.path.open("wb") as output:
            async for chunk in stream(64 * 1024):
                if not prefix:
                    prefix = chunk
                    # A mislabelled web page or non-table must keep its ordinary cap.
                    if content_kind(chunk, mime) in {"html", "pdf"} or (
                        not chunk.startswith(b"PK\x03\x04") and b"\0" in chunk
                    ):
                        cap = direct.TEXT_CAP
                if output.tell() + len(chunk) > cap:
                    if cap == TRANSFER_LIMIT:
                        raise BodyTooLarge(f"Table exceeds size cap of {cap} bytes")
                    raise BodyTooLarge(f"Response exceeds size cap of {cap} bytes")
                output.write(chunk)
        if self.path.stat().st_size <= direct.TEXT_CAP:
            return self.path.read_bytes()
        self.prefix_only = True
        return prefix


async def _worker(path: Path, focus: Focus, encoding: str, deadline: float) -> str:
    # Pass the question over stdin. The only path the child receives is daemon-generated.
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "hearth.engine.table_scan",
        str(path),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    # The worker stops itself shortly before the deadline and reports what it has found.
    budget = max(0.0, deadline - asyncio.get_running_loop().time() - 2.0)
    payload = json.dumps(
        [focus.query, min(focus.limit, TABLE_RESULT_LIMIT), encoding, budget]
    ).encode()
    communication = asyncio.create_task(process.communicate(payload))
    child = psutil.Process(process.pid)
    try:
        async with asyncio.timeout_at(deadline):
            while not communication.done():
                await asyncio.wait({communication}, timeout=0.1)
                with suppress(psutil.NoSuchProcess):
                    if not communication.done() and child.memory_info().rss > 256 * 1024**2:
                        raise ValueError("Table parser exceeded 256 MiB of memory")
            body, _ = communication.result()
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
    workbook = raw.body.startswith(b"PK\x03\x04")
    if raw.status != 200:
        return None
    kind: Literal["office", "text", "other_office"] = "office" if workbook else "text"
    # A ZIP at a table URL can be another Office format even when its MIME is correct.
    if workbook and not downloader.prefix_only:
        office = office_kind(raw)
        if office is None:
            return None
        if office != "xlsx":
            kind = "other_office"
    else:
        supported = mime.partition(";")[0].strip().lower() in _TABLE_TYPES
        text_file = (
            raw.body
            and b"\0" not in raw.body
            and content_kind(raw.body, mime) not in {"html", "pdf"}
        )
        if not supported or not (workbook or text_file):
            return None
    text = "" if workbook else raw.body.decode(errors="replace")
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
    return TableSource(
        final_url=raw.final_url,
        hops=tuple(downloader.hops),
        fetched_at=raw.fetched_at,
        encoding=encoding,
        mime=mime,
        kind=kind,
    )


async def _source_or_reply(
    store: TableStore, downloader: _TableDownload, url: str, options: ScrapeOptions
) -> tuple[TableSource, bool] | RawResource | Document:
    started = time.time()
    async with store.downloading():
        stored = await store.pin(downloader.path, options, started)
        if stored is not None:
            await stored.check_hops(downloader.gate)
            return stored, True
        raw = await downloader.fetch(url, timeout=options.budget_s)
        source = await asyncio.to_thread(_source, raw, downloader)
        if not isinstance(source, TableSource):
            return source if downloader.focused and source is not None else raw
        if not downloader.path.exists():
            downloader.path.write_bytes(raw.body)
        await store.publish(downloader.path, source)
        return (source, False) if downloader.focused and source.kind != "other_office" else raw


def _whole(url: str, path: Path, source: TableSource) -> Document:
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
    return document.model_copy(update={"cached": True, "tier": "cache"})


async def fetch_table(
    source: DirectClient,
    url: str,
    focus: Focus | None,
    options: ScrapeOptions,
    deadline: float,
    cache: CacheSettings | None = None,
    *,
    slots: asyncio.Semaphore | None = None,
) -> RawResource | Document:
    if not table_url(url):
        return await source.fetch(url, timeout=options.budget_s)
    store = TableStore(url, cache or CacheSettings())
    root = hearth_home() / "run" / "tables"
    root.mkdir(parents=True, exist_ok=True)
    async with AsyncExitStack() as stack:
        if slots is not None and focus is not None:
            budget = current_budget.get()
            with budget.reader_queue() if budget else nullcontext():
                await stack.enter_async_context(slots)
        directory = stack.enter_context(tempfile.TemporaryDirectory(dir=root))
        path = Path(directory) / "input"
        downloader = _TableDownload(source, path, focused=focus is not None)
        entry = await _source_or_reply(store, downloader, url, options)
        if isinstance(entry, (Document, RawResource)):
            return entry
        resource, stored = entry
        if focus is None or resource.kind == "other_office":
            return await asyncio.to_thread(_whole, url, path, resource)
        if (budget := current_budget.get()) is not None:
            # The scan window still respects an explicit hard deadline.
            budget.extend_to(options.budget_s)
        scan_deadline = request_deadline(deadline)
        if focus.deadline is not None:
            scan_deadline = min(scan_deadline, focus.deadline)
        result = await _worker(path, focus, resource.encoding, scan_deadline)
        return Document(
            url=url,
            final_url=resource.final_url,
            status="ok",
            tier="cache" if stored else "direct",
            http_status=200,
            fetched_at=resource.fetched_at,
            content_type=resource.kind,
            markdown=result,
            stats=stats(result),
            cached=stored,
            meta={"focused_read": "true", "table_lookup": "true"},
        )


async def needs_source(
    document: Document, url: str, settings: CacheSettings, gate: Gatekeeper
) -> bool:
    focus = current_focus.get()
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
        and bool(document.meta.get("native_record") or urlsplit(url).path.lower().endswith(".json"))
    )
