"""Private daily records of documents returned by the daemon. Only hosts leave the URL parser."""

import asyncio
import json
import logging
import re
import sys
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from datetime import time as day_time
from pathlib import Path
from urllib.parse import urlsplit

import psutil
from starlette.requests import Request

from hearth.config.private_files import secure_artifact
from hearth.models import Document, SearchResponse, SearchStatus
from hearth.reading.peer import peer_identity
from hearth.request_context import client_scope
from hearth.system.directories import Directory, open_directory
from hearth.system.files import private_mode
from hearth.system.locks import lock

log = logging.getLogger(__name__)
_NAME = re.compile(r"[a-zA-Z0-9_-]{1,80}")
_DAILY = re.compile(r"reads-(\d{4}-\d{2}-\d{2})\.jsonl")
_RAW = {
    "/v1/scrape": "scrape",
    "/v1/batch": "batch_scrape",
    "/v1/search": "search",
    "/v1/batch-search": "batch_search",
    "/v1/evidence-read": "evidence",
    "/v1/evidence": "evidence",
    "/v1/map": "map",
    "/v1/map/report": "map",
    "/v1/crawl": "crawl",
    "/v1/crawl/report": "crawl",
    "/v1/changes": "changes",
}


class _Peer(psutil.Process):
    def cmdline(self) -> list[str]:
        # On POSIX psutil expands a long process name from argv[0]. Use only the
        # kernel name, even when the OS truncates it.
        return []


def client_chain(pid: int | None, connected: float) -> list[dict[str, object]]:
    chain: list[dict[str, object]] = []
    peer: _Peer | None = None
    latest = connected  # Neither a reused peer PID nor a younger parent is its original owner.
    with suppress(OSError, psutil.Error):  # An inaccessible parent ends the chain.
        while pid and len(chain) < 4:
            proc = _Peer(pid)
            if peer is None:
                peer = proc
            with proc.oneshot():
                start = proc.create_time()
                if start > latest:
                    break
                chain.append({"pid": pid, "name": Path(proc.name()).name, "start": start})
                pid, latest = proc.ppid(), start
    try:
        return chain if peer and peer.is_running() else []
    except psutil.Error:
        return []


@contextmanager
def _directory(folder: Path) -> Iterator[Directory]:
    # Anchor both folders: neither a replaced daily file nor a linked reads directory
    # redirects an append, chmod, or retention sweep.
    mode = private_mode(folder)
    folder.parent.mkdir(mode=mode, parents=True, exist_ok=True)
    with open_directory(folder.parent, folder.name, create=True, mode=mode) as reads:
        yield reads


# Separate from the reader's executor: only field dictionaries and peer IDs are queued.
_writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="read-journal")


class ReadJournal:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self._last: Future[None] | None = None
        self._failed = False
        self._lock = threading.Lock()

    def submit(self, caller: "Caller", start: datetime, ms: int, fields: dict[str, object]) -> None:
        try:
            self._last = _writer.submit(caller.append, start, ms, fields)
        except RuntimeError as exc:
            self.unavailable(exc)

    async def drain(self) -> None:
        if self._last is not None:
            await asyncio.wrap_future(self._last)

    def unavailable(self, error: Exception) -> None:
        with self._lock:
            if not self._failed:
                self._failed = True
                log.warning(
                    {
                        "operation": "diagnostic",
                        "event": "read_journal_unavailable",
                        "reason": type(error).__name__,
                    }
                )

    def write(self, day: date, row: dict[str, object]) -> None:
        data = (json.dumps(row, separators=(",", ":")) + "\n").encode()
        with _directory(self.folder) as directory:

            def opener(name: str, flags: int) -> int:
                try:
                    return secure_artifact(directory.open(name, flags, wait=False))
                except FileNotFoundError:
                    # On macOS two simultaneous openat(O_CREAT) calls on a new file
                    # can give the second writer ENOENT. The other daemon created it.
                    return secure_artifact(directory.open(name, flags, wait=False))

            # One O_APPEND write per row, also when two installed daemons share a home.
            with open(f"reads-{day}.jsonl", "ab", buffering=0, opener=opener) as output:
                if sys.platform == "win32":
                    # Windows finds the end and writes in two steps: a second writer between
                    # them would be overwritten. Closing the file releases the lock.
                    lock(output)
                if output.write(data) != len(data):
                    raise OSError("Incomplete journal append")

    def prune(self, today: date) -> None:
        oldest = today - timedelta(days=89)
        try:
            with _directory(self.folder) as directory:
                for name in directory.names():
                    if not (match := _DAILY.fullmatch(name)):
                        continue
                    try:
                        day = date.fromisoformat(match[1])
                    except ValueError:
                        continue
                    if day < oldest:
                        with suppress(FileNotFoundError):  # Another daemon may have pruned it.
                            directory.unlink(name)
        except OSError as exc:
            self.unavailable(exc)

    async def daily(self) -> None:
        while True:
            now = datetime.now(UTC)
            midnight = datetime.combine(now.date() + timedelta(days=1), day_time.min, UTC)
            await asyncio.sleep((midnight - now).total_seconds())
            await asyncio.to_thread(self.prune, datetime.now(UTC).date())

    async def bind(self, request: Request) -> AsyncIterator[None]:
        """FastAPI has parsed a POST's JSON before resolving this dependency. Keep only
        the surface and command in the context inherited by stream and crawl tasks."""
        route = request.scope["route"].path
        reply = route == "/v1/reply/tools/{name}"
        tool = request.path_params["name"] if reply else _RAW.get(route)
        if tool is None or not _NAME.fullmatch(tool) or request.method != "POST":
            yield
            return
        try:
            body = await request.json()
        except ValueError:
            yield  # Leave malformed wire input to the endpoint's validation.
            return
        source = body.get("source", "mcp" if reply else "cli") if isinstance(body, dict) else None
        if source not in ("cli", "mcp"):
            yield
            return
        pid, connected = peer_identity(request)
        token = _caller.set(Caller(self, source, tool.removeprefix("cli_"), pid, connected))
        try:
            # Pages held open for one agent's session answer that session only.
            with client_scope(pid if source == "mcp" else None):
                yield
        finally:
            _caller.reset(token)


@dataclass(frozen=True)
class Caller:
    journal: ReadJournal
    surface: str
    tool: str
    pid: int | None
    connected: float

    def append(self, start: datetime, ms: int, fields: dict[str, object]) -> None:
        try:
            self.journal.write(
                start.date(),
                {
                    "start": start.isoformat(),
                    "ms": ms,
                    **fields,
                    "surface": self.surface,
                    "tool": self.tool,
                    "client": client_chain(self.pid, self.connected),
                },
            )
        except Exception as exc:
            # Journal I/O and local process inspection are best effort, including on
            # platforms with restricted process information. Never log field values.
            self.journal.unavailable(exc)


_caller: ContextVar[Caller | None] = ContextVar("journal_caller", default=None)
_search_pages: ContextVar[set[str] | None] = ContextVar("journal_search_pages", default=None)


def _host(url: str) -> str:
    try:
        host = urlsplit(url).hostname or ""
    except ValueError:
        return ""
    return host if all(c.isalnum() or c in "._-:" for c in host) else ""


@dataclass
class Page:
    start: datetime
    clock: float
    document: Document | None = None

    def returned(self, document: Document) -> Document:
        self.document = document
        return document


_page: ContextVar[Page | None] = ContextVar("journal_page", default=None)


def _milliseconds(clock: float) -> int:
    return round((time.monotonic() - clock) * 1000)


def _document(caller: Caller, url: str, page: Page, document: Document, *, cached: bool) -> None:
    host, final = _host(url), _host(document.final_url)
    block = document.block.kind if document.block else ""
    egress = document.diagnostics.egress
    fields: dict[str, object] = {
        "host": host,
        "tier": document.tier,
        "status": document.status,
        "block": block if _NAME.fullmatch(block) else None,
        "cached": cached,
        "words": document.stats.words,
        "egress": egress if _NAME.fullmatch(egress) else None,
    }
    if final and final != host:
        fields["final_host"] = final
    caller.journal.submit(caller, page.start, _milliseconds(page.clock), fields)


@contextmanager
def page_read(url: str) -> Iterator[Page]:
    """A recovery can enter another reader. Only its outer page writes the final outcome."""
    if (parent := _page.get()) is not None:
        yield parent
        return
    page = Page(datetime.now(UTC), time.monotonic())
    token = _page.set(page)
    try:
        yield page
    finally:
        _page.reset(token)
        caller, doc = _caller.get(), page.document
        if caller and doc is not None and not (doc.block and doc.block.kind == "not_started"):
            if (seen := _search_pages.get()) is not None:
                seen.add(url)
            _document(caller, url, page, doc, cached=doc.cached)


async def record_search(
    work: Awaitable[SearchResponse], status_of: Callable[[SearchResponse], SearchStatus]
) -> SearchResponse:
    """The caller supplies search health so the journal records the search service's verdict."""
    caller = _caller.get()
    if caller is None:
        return await work
    start, clock = datetime.now(UTC), time.monotonic()
    seen: set[str] = set()
    token = _search_pages.set(seen)
    results, status = 0, "error"
    try:
        response = await work
        results, status = len(response.results), status_of(response)
        if response.cached:
            for result in response.results:
                # An unrefreshed attachment comes straight out of the listing cache.
                if result.document is not None and result.url not in seen:
                    _document(caller, result.url, Page(start, clock), result.document, cached=True)
        return response
    finally:
        _search_pages.reset(token)
        caller.journal.submit(
            caller, start, _milliseconds(clock), {"results": results, "status": status}
        )
