"""Spool a focused table within the normal direct reader's admission and deadline."""

import asyncio
import json
import sys
import tempfile
import time
from contextlib import AsyncExitStack, aclosing, nullcontext, suppress
from pathlib import Path
from urllib.parse import urlsplit
from zipfile import BadZipFile, ZipFile

import httpx
import psutil

from hearth.config import CacheSettings, hearth_home
from hearth.engine import direct
from hearth.engine.detect import detect
from hearth.engine.direct import BodyTooLarge, DirectClient, RawResource, content_kind
from hearth.engine.documents import stats
from hearth.engine.inflate import REFUSED, body_encoding
from hearth.engine.resources import from_raw
from hearth.engine.table_archive import GZIP_MAGIC, size_text
from hearth.engine.table_store import TableKind, TableSource, TableStore
from hearth.models import BlockInfo, Document, ScrapeOptions
from hearth.ports import Gatekeeper
from hearth.read_focus import TABLE_RESULT_LIMIT, Focus, current_focus, table_preview, table_url
from hearth.request_budget import current_budget, request_deadline
from hearth.request_context import current_job

# A row query streams a data file to disk up to this size. It covers FAOSTAT's 32.4 MiB
# production file with room to grow; the 260.8 MiB trade file stays out: its download alone
# would take most of a read's 30 s (2026-11-30 measurements, docs/DESIGN.md section 5).
TRANSFER_LIMIT = 96 * 1024**2

_TABLE_TYPES = {
    "",
    "text/plain",
    "text/csv",
    "application/csv",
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
_DATA_MEMBERS = (".csv", ".tsv", ".txt")
# The first entry of a workbook's ZIP is one of its own parts.
_WORKBOOK_PARTS = ("[content_types].xml", "xl/", "_rels/", "docprops/", "customxml/")


def _table_type(mime: str) -> bool:
    # SDMX services label CSV as application/vnd.sdmx.data+csv (OECD, 2026-11-30).
    return mime in _TABLE_TYPES or mime.endswith("+csv")


def _first_member(prefix: bytes) -> str:
    """The name of a ZIP's first entry, from its local header (30 fixed bytes, then the name)."""
    size = int.from_bytes(prefix[26:28], "little")
    return prefix[30 : 30 + size].decode("utf-8", "replace").lower()


def _data_zip(prefix: bytes) -> bool:
    """A workbook or a zipped data file, not a software archive that would fill the cap."""
    if len(prefix) < 30 + int.from_bytes(prefix[26:28], "little"):
        return True  # a header cut by the first network chunk is judged by its contents later
    name = _first_member(prefix)
    return name.endswith(_DATA_MEMBERS) or name.startswith(_WORKBOOK_PARTS)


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


_BROWSER_CAP = "Browser response exceeds size cap"


def refused_download(url: str, status: int | None, error: BodyTooLarge) -> BodyTooLarge:
    """The browser's size error for a data file whose plain request the site refused.

    dol.gov answers hearth's plain request for its 87.4 MB childcare workbook with 403
    "Access Denied", and the browser route carries 5 MiB; the reply said "Check the URL and
    network connection" (2026-11-30). The refusal stands; the reply now says both facts.
    """
    if status is None or not table_url(url) or not str(error).startswith(_BROWSER_CAP):
        return error
    return BodyTooLarge(
        f"{error}. The site refused hearth's plain HTTP request (HTTP {status}), which reads "
        f"data files up to {size_text(TRANSFER_LIMIT)}; the browser route carries "
        f"{size_text(direct.TEXT_CAP)}"
    )


def size_failure(error: str) -> BlockInfo | None:
    """A size refusal on any address is said as one, never as a network failure.

    The UN's 16.2 MiB WPP2024 .csv.gz read in the browser answered `ERROR (network)` with
    "Check the URL and network connection" (2026-11-30 statistics re-run).
    """
    if "exceeds size cap" not in error:
        return None
    return BlockInfo(
        kind="size_limit",
        evidence=error,
        suggestion="The response is larger than this reader carries. Use a smaller file or "
        "another source.",
    )


def table_failure(url: str, error: str) -> BlockInfo | None:
    if not table_url(url):
        return None
    if error.startswith(_BROWSER_CAP):
        return BlockInfo(
            kind="size_limit",
            evidence=error,
            suggestion="Read a smaller download of the same data (an extract, a CSV or a "
            "single year) or another source.",
        )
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
    if error == REFUSED:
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
        # A gzip or deflate body is written decoded, under the same caps (engine/inflate.py);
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
                            or (zipped and not _data_zip(chunk))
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


def _zip_kind(path: Path) -> TableKind | None:
    try:
        with ZipFile(path) as archive:
            names = archive.namelist()
    except (BadZipFile, OSError):
        return None
    if "xl/workbook.xml" in names:
        return "office"
    # A ZIP at a table URL can be another Office format even when its MIME is correct.
    if "word/document.xml" in names or "ppt/presentation.xml" in names:
        return "other_office"
    return "zip" if any(name.lower().endswith(_DATA_MEMBERS) for name in names) else None


def _source(raw: RawResource, downloader: _TableDownload) -> TableSource | Document | None:
    mime = raw.headers.get("content-type", "")
    zipped = raw.body.startswith(b"PK\x03\x04")
    if raw.status != 200:
        return None
    if zipped:
        if not downloader.path.exists():
            downloader.path.write_bytes(raw.body)
        if (kind := _zip_kind(downloader.path)) is None:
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
        # A whole read of a file within the inline cap keeps the ordinary reader and cache.
        kept = downloader.focused or downloader.prefix_only or source.kind in {"zip", "gzip"}
        return (source, False) if kept and source.kind != "other_office" else raw


def _whole(url: str, path: Path, source: TableSource, stored: bool) -> Document:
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
    return document.model_copy(update={"cached": stored, "tier": "cache" if stored else "direct"})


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


def _preview_lead(path: Path, source: TableSource) -> str:
    """Why a whole read shows columns and first rows, and how to read the rows."""
    size = path.stat().st_size
    if size > direct.TEXT_CAP:
        why = (
            f"This data file is {size_text(size)} ({size:,} bytes), over the "
            f"{size_text(direct.TEXT_CAP)} limit for reading a file whole, so offset cannot "
            "page it."
        )
    else:
        why = "This is a zipped data file, which is not read whole."
    return (
        f"{why} A query reads all of its rows (up to {size_text(TRANSFER_LIMIT)}): pass row "
        "values and an exact column name. Its columns and first rows:"
    )


def _scan_deadline(focus: Focus, options: ScrapeOptions, deadline: float) -> float:
    if (budget := current_budget.get()) is not None:
        # The scan window still respects an explicit hard deadline.
        budget.extend_to(options.budget_s)
    scan_deadline = request_deadline(deadline)
    return min(scan_deadline, focus.deadline) if focus.deadline is not None else scan_deadline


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
    whole = focus is None and table_preview.get()
    async with AsyncExitStack() as stack:
        if slots is not None and (focus is not None or whole):
            budget = current_budget.get()
            with budget.reader_queue() if budget else nullcontext():
                await stack.enter_async_context(slots)
        directory = stack.enter_context(tempfile.TemporaryDirectory(dir=root))
        path = Path(directory) / "input"
        downloader = _TableDownload(source, path, focused=focus is not None, whole=whole)
        entry = await _source_or_reply(store, downloader, url, options)
        if isinstance(entry, (Document, RawResource)):
            return entry
        resource, stored = entry
        large = path.stat().st_size > direct.TEXT_CAP
        packed = resource.kind in {"zip", "gzip"}
        if whole and resource.kind != "other_office" and (large or packed):
            ask = Focus("", TABLE_RESULT_LIMIT)
            scan_by = _scan_deadline(ask, options, deadline)
            body = await _worker(path, ask, resource.encoding, scan_by)
            lead = _preview_lead(path, resource)
            return _lookup(url, resource, stored, f"{lead}\n{body}", table_preview="true")
        if focus is None or resource.kind == "other_office":
            return await asyncio.to_thread(_whole, url, path, resource, stored)
        result = await _worker(
            path, focus, resource.encoding, _scan_deadline(focus, options, deadline)
        )
        return _lookup(url, resource, stored, result)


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
