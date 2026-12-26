"""SQLite WAL cache. Each operation runs entirely on a worker thread."""

import asyncio
import functools
import hashlib
import json
import logging
import math
import sqlite3
import threading
import time
from collections.abc import Callable
from contextlib import closing, nullcontext
from contextvars import Context
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ValidationError

from hearth.cache import inputs as cache_inputs
from hearth.cache import maintenance as cache_maintenance
from hearth.cache import ocr_pages
from hearth.cache.freshness import RECORD_TTL, STOCK_TTL_S, stock_bearing
from hearth.cache.kept import KeptConnection
from hearth.cache.reader_inputs import OPTIONAL_READER_INPUTS as _OPTIONAL_READER_INPUTS
from hearth.cache.reader_inputs import READER_FILES as _READER_FILES
from hearth.cache.recovery import supersedes_other_setting
from hearth.config import CacheSettings, paths
from hearth.config.private_database import private_database
from hearth.egress.context import cache_partition
from hearth.models import Document, ScrapeOptions, SearchOptions, SearchResponse, SearchStatus
from hearth.output.warning_text import marked_incomplete
from hearth.reading.focus import (
    PDF_REPLY_FULL,
    PDF_SEARCH,
    current_focus,
    reply_chars,
    searching_pdf,
)
from hearth.reading.pdf_named import request
from hearth.system.files import remove_tree
from hearth.system.locks import lock
from hearth.text.links import home_landing
from hearth.text.urls import normalize_url

type Table = Literal["documents", "searches"]
# 4: PDFs cached before open tables and scripts were kept would stay flattened for a week.
# 5: the same for PDFs cached before financial statements became tables.
CACHE_SCHEMA_VERSION = 5
logger = logging.getLogger(__name__)
_MAINTENANCE_INTERVAL_S = 30.0
_hashing = threading.Lock()


def document_key(url: str, options: ScrapeOptions) -> str:
    return _key(
        [
            # A client-side route (`#/north`) is another page of the same document: the script
            # draws a different page for it. A plain anchor is not.
            normalize_url(url, keep_route=True),
            options.mode,
            options.include_links,
            options.include_images,
            options.screenshots,
            bool(options.fallback),
            cache_partition(),
            # Appended only when set, so keys cached before the option existed stay valid.
            *([options.first_page] if options.first_page != 1 else []),
            *(["browser_recovery"] if options.browser_recovery else []),
            *(["browser_http"] if options.browser_http else []),
            *([("wait_for", options.wait_for)] if options.wait_for is not None else []),
        ]
    )


def _free_success(document: Document) -> bool:
    # The opt-in can change the answer to a block. It cannot change a free, successful read.
    return (
        document.ok and document.tier != "fallback" and document.meta.get("provider") != "firecrawl"
    )


def deadline_limited_block(document: Document) -> bool:
    """The request ran out of time before the reader finished handling the block."""
    return document.status == "blocked" and not {
        "browser_recovery_skipped_deadline",
        "fallback_skipped_deadline",
    }.isdisjoint(document.diagnostics.warnings)


def _searched_key(url: str, options: ScrapeOptions) -> str:
    """A PDF read for a query: every page the time allowed, beside the ordinary window."""
    return _key([document_key(url, options), PDF_SEARCH])


def _page_window(document: Document) -> bool:
    """A PDF reading that stopped at the page cap before the PDF's end (engine/pdf/reader.py)."""
    meta = document.meta
    return (
        document.content_type == "pdf"
        and "pdf_partial" in document.diagnostics.warnings
        and meta.get(PDF_SEARCH) != "true"
        and meta.get("pdf_last_page", "") != meta.get("pdf_pages", "")
    )


def _stopped_short(document: Document) -> bool:
    """A PDF parsed only until an earlier reply was full, and this read takes more of it."""
    if PDF_REPLY_FULL not in document.diagnostics.warnings:
        return False
    shown = reply_chars.get()
    return shown is None or len(document.markdown) < shown


def _other_pages(document: Document, options: ScrapeOptions) -> bool:
    """A scan read for one query's pages does not hold what this query asks for."""
    meta = document.meta
    if "pdf_partial" not in document.diagnostics.warnings:
        return False
    focus = current_focus.get()
    wanted = request(focus.query, options.first_page) if focus else None
    if wanted is None:
        return "pdf_named" in meta
    if "pdf_ocr" not in document.diagnostics.warnings:
        return False
    return any(
        f"<!-- page {page} (OCR) -->" not in document.markdown
        and f"<!-- page {page} -->" not in document.markdown
        for page in range(wanted.first, min(wanted.last, int(meta.get("pdf_pages", 0))) + 1)
    )


def source_epoch(root: Path, extra: tuple[Path, ...] = ()) -> str:
    """A short hash of the Python source under `root` and the `extra` files; "unknown" when
    `root` holds none."""
    digest = hashlib.sha256()
    files = sorted(root.rglob("*.py")) if root.is_dir() else []
    for path in files:
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(path.read_bytes())
    for path in extra:
        digest.update(path.name.encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()[:12] if files else "unknown"


@functools.cache
def reader_epoch() -> str:
    """Which reader code a cached reading came from: other code does not reuse it.

    After an update the cache answered for hours with pages read by the old rules: a library
    page without its facts block and a store locator without its "search app" line, both
    "Cached · 2 h old" (2026-11-26). Hashed once per process, on first use: every Python file
    under `engine/`, shared extraction inputs and installed travel reader hooks.
    """
    base = Path(__file__).parents[1]
    try:
        extra = tuple(base / name for name in _READER_FILES)
        optional = sorted(
            path for pattern in _OPTIONAL_READER_INPUTS for path in base.glob(pattern)
        )
        return source_epoch(base / "engine", (*extra, *optional))
    except OSError as exc:
        logger.warning(
            "Reader source could not be hashed for the cache key (%s)", type(exc).__name__
        )
        return "unknown"


def _hash_reader() -> None:
    with _hashing:  # A second caller waits for the first instead of reading the files again.
        reader_epoch()


async def reader_hashed() -> None:
    """Have `reader_epoch` ready before a key needs it, off the event loop.

    Its 300 files take half a second on Windows. Read on the loop, they stopped every other
    call, and a page read shortly before its deadline was lost.
    """
    await asyncio.to_thread(_hash_reader)


def _key(value: object) -> str:
    return hashlib.sha256(
        json.dumps([CACHE_SCHEMA_VERSION, reader_epoch(), value], sort_keys=True).encode()
    ).hexdigest()


def _drop_older(conn: sqlite3.Connection, keys: tuple[str, ...], created: float) -> None:
    conn.executemany(
        "DELETE FROM documents WHERE key=? AND created<?", [(k, created) for k in keys]
    )


@dataclass(frozen=True)
class _Sibling:
    key: str
    require_source: bool  # An offline projection must still have its original reading.


def _overtaken(
    held: Callable[[str], float | None], key: str, siblings: tuple[_Sibling, ...], created: float
) -> bool:
    """Whether a newer reading, or a vanished source, keeps this one from being written.

    `held` says when the reading now stored under a key was read.
    """
    times = {name: held(name) for name in (key, *(sibling.key for sibling in siblings))}
    sources = [sibling.key for sibling in siblings if sibling.require_source]
    # A projection needs the reading it came from: the other view's, or the one under this key
    # that it replaces. A 404 may already have replaced that and itself expired.
    if sources and created not in {times[name] for name in (key, *sources)}:
        return True
    return any((at := times[sibling.key]) is not None and at > created for sibling in siblings)


def _placement(
    url: str, options: ScrapeOptions, document: Document, *, require_source: bool
) -> tuple[str, tuple[_Sibling, ...]]:
    """The key a reading is stored under, and the keys of the readings it is newer than.

    A PDF's ordinary window and its searched pages are two views of one download, so a newer
    reading replaces both. The other browser-recovery setting is a sibling too when recovery
    cannot change the answer (cache/recovery.py).
    """
    ordinary, expanded = document_key(url, options), _searched_key(url, options)
    searching = document.meta.get(PDF_SEARCH) == "true"
    siblings = [_Sibling(ordinary if searching else expanded, require_source=require_source)]
    if supersedes_other_setting(document):
        other = options.model_copy(update={"browser_recovery": not options.browser_recovery})
        siblings += [
            _Sibling(key(url, other), require_source=False) for key in (document_key, _searched_key)
        ]
    return (expanded if searching else ordinary), tuple(siblings)


class SQLiteCache:
    def __init__(
        self,
        path: Path | None = None,
        settings: CacheSettings | None = None,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.path = private_database(path) if path is not None else paths().cache_db
        self.settings = settings or CacheSettings()
        self._clock = clock
        self._lock = threading.Lock()
        self.kept = KeptConnection(functools.partial(self._connect, shared=True), self._lock)
        self._warned = False
        self._timer: asyncio.TimerHandle | None = None
        self._maintenance: asyncio.Task[None] | None = None
        self._closed = False

    def _connect(self, *, shared: bool = False) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=10, check_same_thread=not shared)
        conn.execute("PRAGMA journal_mode=WAL")
        for table in ("documents", "searches"):
            conn.execute(
                f"CREATE TABLE IF NOT EXISTS {table} "
                "(key TEXT PRIMARY KEY, payload TEXT NOT NULL, "
                "created REAL NOT NULL, expires REAL NOT NULL)"
            )
        cache_inputs.ensure_schema(conn)
        conn.commit()
        return conn

    def _read[T: BaseModel](
        self, table: Table, key: str, model: type[T], max_age: int | None, alternate: str | None
    ) -> T | None:
        now = self._clock()
        with self._lock, self.kept.lookup() as conn:
            rows = conn.execute(
                {
                    "documents": "SELECT key, payload, created, expires FROM documents "
                    "WHERE key IN (?, ?) ORDER BY created DESC, key=? DESC",
                    "searches": "SELECT key, payload, created, expires FROM searches WHERE key=?",
                }[table],
                (key, alternate, key) if table == "documents" else (key,),
            ).fetchall()
            for stored_key, payload, created, expires in rows:
                if now >= expires or (max_age is not None and now - created >= max_age):
                    continue
                try:
                    result = model.model_validate_json(payload)
                except ValidationError as exc:
                    self._warn_once(exc)
                    continue
                if stored_key == key or (isinstance(result, Document) and _free_success(result)):
                    return result
        return None

    def _write(
        self,
        table: Table,
        key: str,
        payload: str,
        created: float,
        ttl: float,
        source: bytes | None = None,
        siblings: tuple[_Sibling, ...] = (),
    ) -> None:
        with self._lock, cache_maintenance.writing(self.path), closing(self._connect()) as conn:
            # An offline projection, or a read that began earlier, may finish after a newer one.
            if siblings:
                conn.execute("BEGIN IMMEDIATE")

            def held(name: str) -> float | None:
                row = conn.execute("SELECT created FROM documents WHERE key=?", (name,)).fetchone()
                return float(row[0]) if row else None

            if siblings and _overtaken(held, key, siblings, created):
                return
            written = conn.execute(
                {
                    "documents": "INSERT INTO documents VALUES (?, ?, ?, ?) ON CONFLICT(key) "
                    "DO UPDATE SET payload=excluded.payload, created=excluded.created, "
                    "expires=excluded.expires WHERE excluded.created >= documents.created",
                    "searches": "INSERT OR REPLACE INTO searches VALUES (?, ?, ?, ?)",
                }[table],
                (key, payload, created, created + ttl),
            )
            if table == "documents" and written.rowcount:
                # An expired 404 must not expose a PDF from before the file disappeared.
                _drop_older(conn, tuple(sibling.key for sibling in siblings), created)
                if source is None:
                    conn.execute("DELETE FROM document_inputs WHERE key=?", (key,))
                else:
                    conn.execute(
                        "INSERT OR REPLACE INTO document_inputs VALUES (?, ?, ?)",
                        (key, created, source),
                    )
            conn.commit()

    def _discard(self, keys: tuple[str, ...], created: float) -> None:
        """Forget what these keys held before `created`; their inputs go with them."""
        with self._lock, closing(self._connect()) as conn:
            # Most pages have nothing stored: that read must not take the database's write lock.
            held = (
                conn.execute(
                    "SELECT 1 FROM documents WHERE key=? AND created<?", (key, created)
                ).fetchone()
                for key in keys
            )
            if not any(held):
                return
            with cache_maintenance.writing(self.path):
                _drop_older(conn, keys, created)
                conn.commit()

    def schedule_maintenance(self) -> None:
        """One timer for any number of commits. A new daemon also checks the previous file."""
        if self._timer is None and not self._closed:
            self._timer = asyncio.get_running_loop().call_later(
                _MAINTENANCE_INTERVAL_S, self._start_maintenance, context=Context()
            )

    def _start_maintenance(self) -> None:
        self._timer = None
        if self._maintenance is not None and not self._maintenance.done():
            # A write during a long pass needs another check, never a queued worker.
            self.schedule_maintenance()
        else:
            self._maintenance = asyncio.create_task(self.maintain())

    def _maintain(self) -> bool:
        # A WAL reader can use another connection while this one evicts rows.
        with cache_maintenance.maintenance_turn(self.path) as acquired:
            if not acquired:
                return False
            try:
                with closing(self._connect()) as conn:
                    return self._prune(conn)
            except sqlite3.OperationalError as exc:
                # A writer without the cooperative lock may already own SQLite's write lock.
                if exc.sqlite_errorcode & 0xFF == sqlite3.SQLITE_BUSY:
                    return False
                raise

    async def maintain(self) -> None:
        try:
            if not await asyncio.to_thread(self._maintain):
                self.schedule_maintenance()
        except (OSError, sqlite3.DatabaseError) as exc:
            self._warn_once(exc)

    async def close(self) -> None:
        """All acknowledged writes are committed. Join a running pass; defer an unstarted one."""
        self._closed = True
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if self._maintenance is not None:
            await self._maintenance
        await asyncio.to_thread(self.kept.close)

    def _prune(self, conn: sqlite3.Connection) -> bool:
        conn.execute("PRAGMA busy_timeout=0")
        conn.execute("PRAGMA secure_delete=ON")
        with cache_maintenance.writer_probe(self.path, self._lock.locked) as busy:
            if not cache_maintenance.expire(conn, self._clock(), busy) or not self._evict(
                conn, busy
            ):
                return False
            # Old frames can contain deleted text even after a passive checkpoint. Retry if
            # a reader still holds its snapshot, without waiting for its transaction to end.
            if busy():
                return False
            conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
            return not conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]

    def _evict(self, conn: sqlite3.Connection, busy: Callable[[], bool]) -> bool:
        page_size = conn.execute("PRAGMA page_size").fetchone()[0]
        target = self.settings.max_bytes // page_size
        limit = target
        while True:
            if busy():
                return False
            pages = conn.execute("PRAGMA page_count").fetchone()[0]
            free = conn.execute("PRAGMA freelist_count").fetchone()[0]
            live = pages - free
            if live <= limit:
                break
            # Free 1% at capacity so small writes do not rebuild a full database each pass.
            limit = target - target // 100
            count = conn.execute(
                "SELECT (SELECT count(*) FROM documents) + (SELECT count(*) FROM searches)"
            ).fetchone()[0]
            if not count:
                break  # Empty SQLite files have a minimum page footprint.
            batch = min(128, max(1, math.ceil(count * (live - limit) / live)))
            rows = conn.execute(
                "SELECT 'documents', key, created FROM documents UNION ALL "
                "SELECT 'searches', key, created FROM searches ORDER BY created LIMIT ?",
                (batch,),
            ).fetchall()
            for table in ("documents", "searches"):
                conn.executemany(
                    {
                        "documents": "DELETE FROM documents WHERE key=? AND created=?",
                        "searches": "DELETE FROM searches WHERE key=? AND created=?",
                    }[table],
                    [(key, created) for name, key, created in rows if name == table],
                )
            conn.commit()
        # SQLite reuses free pages. Compact only to return excess disk space.
        if pages > target and free:
            return cache_maintenance.compact(conn, busy, self._lock.locked)
        return True

    def _warn_once(self, exc: Exception) -> None:
        if not self._warned:
            self._warned = True
            logger.warning(
                {"operation": "diagnostic", "event": "cache_unusable", "reason": type(exc).__name__}
            )

    async def _load[T: BaseModel](
        self,
        table: Table,
        key: str,
        model: type[T],
        max_age: int | None = None,
        alternate: str | None = None,
    ) -> T | None:
        try:
            return await asyncio.to_thread(self._read, table, key, model, max_age, alternate)
        except (OSError, sqlite3.DatabaseError) as exc:
            self._warn_once(exc)
            return None

    async def _store(
        self,
        table: Table,
        key: str,
        payload: str,
        created: float,
        ttl: float,
        source: bytes | None = None,
        siblings: tuple[_Sibling, ...] = (),
    ) -> None:
        try:
            await asyncio.to_thread(
                self._write, table, key, payload, created, ttl, source, siblings
            )
            self.schedule_maintenance()
        except (OSError, sqlite3.DatabaseError) as exc:
            self._warn_once(exc)

    async def _reading(self, url: str, options: ScrapeOptions) -> Document | None:
        """The stored reading; with a query, the PDF searched for it, never a page window."""
        await reader_hashed()
        alternate = options.model_copy(update={"fallback": not options.fallback})

        async def lookup(key: Callable[[str, ScrapeOptions], str]) -> Document | None:
            return await self._load(
                "documents", key(url, options), Document, options.max_age_s, key(url, alternate)
            )

        window = await lookup(document_key)
        search = searching_pdf()
        expanded = await lookup(_searched_key)
        # A fresh acquisition supersedes both views; equally old views are the same file.
        if expanded and window and expanded.fetched_at != window.fetched_at:
            if expanded.fetched_at > window.fetched_at:
                window = None
            else:
                expanded = None
        stale = expanded if search and expanded and _other_pages(expanded, options) else None
        if search and expanded is not None and stale is None:
            return expanded
        short = window is not None and _stopped_short(window)
        usable = window is not None and not short and (not search or not _page_window(window))
        if usable and stale is None:
            return window
        other = stale or (window if search or short else expanded)
        if (
            other is None
            or other.url != url
            or (source := await self.input_for(url, options, other)) is None
        ):
            return None
        body, expires = source
        view = await asyncio.to_thread(cache_inputs.pdf_view, other, body, options, search)
        if view.ok:
            # A view that still holds less than the file keeps the file for the next one.
            partial = "pdf_partial" in view.diagnostics.warnings
            await self.put(url, options, view, expires=expires, source=body if partial else None)
        return view

    def _input(self, key: str, created: float, max_age: int | None) -> tuple[bytes, float] | None:
        now = self._clock()
        if max_age is not None and now - created >= max_age:
            return None
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT body, expires FROM document_inputs JOIN documents USING (key, created) "
                "WHERE key=? AND created=? AND expires>?",
                (key, created, now),
            ).fetchone()
            return (bytes(row[0]), float(row[1])) if row else None

    async def input_for(
        self, url: str, options: ScrapeOptions, document: Document
    ) -> tuple[bytes, float] | None:
        await reader_hashed()
        # Only free successful readings have inputs. No paid or signed-in response is retained.
        opts = options.model_copy(update={"fallback": False})
        key = _searched_key if document.meta.get(PDF_SEARCH) == "true" else document_key
        try:
            return await asyncio.to_thread(
                self._input, key(url, opts), document.fetched_at.timestamp(), options.max_age_s
            )
        except (OSError, sqlite3.DatabaseError) as exc:
            self._warn_once(exc)
            return None

    async def get(self, url: str, options: ScrapeOptions) -> Document | None:
        if options.fresh:
            return None
        document = await self._reading(url, options)
        if document is None or (
            stock_bearing(document)
            and self._clock() - document.fetched_at.timestamp() >= STOCK_TTL_S
        ):
            return None
        if (
            document.ok
            and home_landing(document.url, document.final_url)
            and not document.meta.get("read_instead")
        ):
            # Rows created before home redirects were recognized can still have a day's TTL.
            return None
        tier = (
            document.tier
            if document.tier in {"fallback", "browser_recovery", "browser_http"}
            else "cache"
        )
        return document.model_copy(update={"cached": True, "tier": tier})

    async def put(
        self,
        url: str,
        options: ScrapeOptions,
        document: Document,
        *,
        source: bytes | None = None,
        expires: float | None = None,
        storable: bool = True,
    ) -> None:
        """Keep a reading, and forget the older ones it replaces.

        A reading the server forbade caching (`storable` false, RFC 9111 section 5.2.2.5) is
        kept nowhere, but it is still newer than what an earlier read left for the page.
        """
        if deadline_limited_block(document) or (ttl := self._ttl(document)) is None:
            return
        if options.fallback and _free_success(document):
            options = options.model_copy(update={"fallback": False})
        await reader_hashed()
        key, siblings = _placement(url, options, document, require_source=expires is not None)
        created = document.fetched_at.timestamp()
        if not storable:
            await self._forget(key, siblings, created)
            return
        await self._store(
            "documents",
            key,
            document.model_dump_json(),
            created,
            min(ttl, expires - created) if expires is not None else ttl,
            source,
            siblings,
        )

    async def _forget(self, key: str, siblings: tuple[_Sibling, ...], created: float) -> None:
        try:
            await asyncio.to_thread(
                self._discard, (key, *(sibling.key for sibling in siblings)), created
            )
        except (OSError, sqlite3.DatabaseError) as exc:
            self._warn_once(exc)

    def _ttl(self, document: Document) -> float | None:
        """How long this reading may answer, or None when it is asked again each time."""
        # A copy read instead of the page stands in for it only as long as a block is
        # remembered; after that the live page is asked again.
        if document.status == "blocked" or {"archived_copy", "open_copy"} & set(
            document.diagnostics.warnings
        ):
            ttl = self.settings.ttl_blocked_s
        elif document.status == "not_found" and document.http_status in (404, 410):
            # The site's own answer, not hearth's reading of an error page (that one is read
            # again each time). Without it a client that loops on one missing file sends the
            # site a request on every call.
            ttl = self.settings.ttl_not_found_s
        elif document.ok and not {"thin_content", "pdf_time_limit", "pdf_unfinished"} & set(
            document.diagnostics.warnings
        ):
            # A read stopped by the clock depends on load; a later read may get further.
            # So does one whose file had not all arrived, and it must not stand for the file.
            # A thin reading has nothing to continue from, so it is asked again each time.
            ttl = (
                self.settings.ttl_file_s
                if document.tier != "fallback"
                and (
                    document.content_type in ("pdf", "text", "json", "xml", "office")
                    # A published transcript does not change; captions may still appear later.
                    or (
                        document.content_type == "video"
                        and "no_transcript" not in document.diagnostics.warnings
                    )
                )
                else self.settings.ttl_html_s
            )
        else:
            return None
        # Continue the reading the caller saw. A retry may show more, so an incomplete
        # copy lasts at most as long as a remembered block, even for a normally week-long file.
        if document.ok and marked_incomplete(document):
            ttl = min(ttl, self.settings.ttl_blocked_s)
        # Forecasts and alert feeds can change within the ordinary 24-hour page lifetime.
        if document.tier == "adapter" and document.meta.get("official_weather") in (
            "forecast",
            "alerts",
        ):
            ttl = min(ttl, 30 if document.meta["official_weather"] == "alerts" else 300)
        if document.tier == "adapter" and (limit := document.meta.get(RECORD_TTL, "")).isdecimal():
            ttl = min(ttl, int(limit))
        if stock_bearing(document):
            ttl = min(ttl, STOCK_TTL_S)
        return ttl

    async def get_search(
        self,
        query: str,
        options: SearchOptions,
        *,
        disabled: tuple[str, ...] = (),
        partition: str | None = None,
        endpoint: str | None = None,
    ) -> SearchResponse | None:
        await reader_hashed()
        response = await self._load(
            "searches",
            _search_key(query, options, disabled=disabled, partition=partition, endpoint=endpoint),
            SearchResponse,
        )
        if response is None or (listing := _engine_listing(options, response)) is None:
            return None
        return listing.model_copy(update={"cached": True, "requested_results": options.max_results})

    async def put_search(  # noqa: PLR0913 - what a listing is keyed by, and its health
        self,
        query: str,
        options: SearchOptions,
        response: SearchResponse,
        *,
        status_of: Callable[[SearchResponse], SearchStatus],
        day: date | None = None,
        disabled: tuple[str, ...] = (),
        partition: str | None = None,
        endpoint: str | None = None,
    ) -> None:
        """The caller supplies search health so the cache can skip unhealthy listings."""
        if response.warnings or status_of(response.for_limit(options.max_results)) != "ok":
            return
        listing = _engine_listing(options, response)
        if listing is None:
            return
        await reader_hashed()
        await self._store(
            "searches",
            _search_key(
                query, options, day, disabled=disabled, partition=partition, endpoint=endpoint
            ),
            json.dumps(listing.with_engine_ranks(), ensure_ascii=False, separators=(",", ":")),
            self._clock(),
            self.settings.ttl_search_s,
        )

    def _clear_tables(self) -> None:
        # TableStore belongs to the home cache. A standalone SQLite file owns no sibling tree.
        if self.path.resolve() != (paths().home / "cache.db").resolve():
            return
        tables = self.path.parent / "cache" / "tables"
        if tables.parent.is_symlink() or tables.is_symlink():
            raise OSError("Cannot clear tables through a symbolic link")
        try:
            index = (tables / "index.lock").open("a", encoding="utf-8")
        except FileNotFoundError:
            return  # No table source has been published in this home.
        with index:
            # TableStore pins, publishes and evicts under this lock. Keep its lock inodes
            # in place so another process cannot open a second lock for the same operation.
            lock(index)
            for entry in tables.iterdir():
                if entry.is_dir() and not entry.is_symlink():
                    remove_tree(entry)

    def _clear_ocr(self) -> None:
        if self.path.resolve() == (paths().home / "cache.db").resolve():
            ocr_pages.clear()

    def _stats(self, clear: bool) -> dict[str, int]:
        writing = cache_maintenance.writing(self.path) if clear else nullcontext()
        with self._lock, writing, closing(self._connect()) as conn:
            if clear:
                conn.execute("DELETE FROM documents")
                conn.execute("DELETE FROM searches")
                conn.commit()
                conn.execute("VACUUM")
                self._clear_tables()
                self._clear_ocr()
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            return {
                "documents": conn.execute("SELECT count(*) FROM documents").fetchone()[0],
                "searches": conn.execute("SELECT count(*) FROM searches").fetchone()[0],
                "bytes": self.path.stat().st_size,
            }

    async def stats(self) -> dict[str, int]:
        return await asyncio.to_thread(self._stats, False)

    async def clear(self) -> dict[str, int]:
        return await asyncio.to_thread(self._stats, True)


def _engine_listing(options: SearchOptions, response: SearchResponse) -> SearchResponse | None:
    # A verified time window uses page dates. Deep annotations can incorporate page text
    # in the snippet itself. Neither may outlive the page or its admission.
    if options.time_range or any(row.page is not None for row in response.results):
        return None
    # Keep only the engines' listings, including on reads of legacy rows: attachments
    # use the page reader's current host policy, paid opt-in and per-document lifetime.
    if any(row.document is not None for row in response.results):
        return response.model_copy(
            update={
                "results": tuple(
                    row.model_copy(update={"document": None}) for row in response.results
                )
            }
        )
    return response


def _search_key(
    query: str,
    options: SearchOptions,
    day: date | None = None,
    *,
    disabled: tuple[str, ...] = (),
    partition: str | None = None,
    endpoint: str | None = None,
) -> str:
    dumped = options.model_dump(exclude={"fallback"} if options.fallback is None else set())
    # Older listings may contain engine controls or out-of-scope pages. A new UTC day
    # also changes both ends of the window, so previously future pages can enter it.
    stamp = (day or datetime.now(UTC).date()).isoformat() if options.time_range else None
    version = "window-v7" if options.time_range else "listings-v6"
    parts: list[object] = [version, query, dumped, stamp]
    if disabled:
        parts.append(disabled)
    route = cache_partition() if partition is None else partition
    if route:
        parts.append(route)
    if endpoint is not None:
        # The engines, their health and the links belong to the service that answered. A
        # listing stored before this part existed has no such key, so none is reused.
        parts.append(("endpoint", endpoint_digest(endpoint)))
    return _key(parts)


def endpoint_digest(url: str) -> str:
    """A short, stable name for a search service: one address written two ways is one name."""
    parts = urlsplit(url.strip())
    address = f"{parts.scheme.lower()}://{parts.netloc.lower()}{parts.path.rstrip('/')}"
    return hashlib.sha256(address.encode()).hexdigest()[:16]
