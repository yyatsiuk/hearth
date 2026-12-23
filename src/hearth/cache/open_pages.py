"""Readings a response forbade storing, held in memory for the agent session that read them.

A read that names no session is neither held nor answered from here.

A page marked `Cache-Control: no-store` is kept out of the disk cache (docs/DESIGN.md section 5).
Its reading stays here for a few minutes, as a browser keeps the page in an open tab, so that the
next question about the same address asks the site nothing.

Which reading answers which request is the disk cache's own rule: this is `SQLiteCache` with its
storage replaced by a dictionary. Nothing here is written to disk or logged.
"""

import asyncio
import time
from collections.abc import Callable, Mapping
from contextvars import Context
from dataclasses import dataclass, field
from datetime import datetime
from typing import NoReturn

from pydantic import BaseModel

from hearth.cache.store import SQLiteCache, Table, _free_success, _overtaken, _Sibling
from hearth.config import CacheSettings
from hearth.models import Document, ScrapeOptions
from hearth.request_context import client_session, current_job
from hearth.text.urls import normalize_url

# A crawl writes the pages it reads to disk and would push a caller's open pages out; an eval
# must read what it is asked to measure.
_NO_HOLD_JOBS = frozenset({"crawl", "eval"})


class _Address(BaseModel):
    url: str


@dataclass(frozen=True, slots=True)
class _Held:
    session: int | None
    address: str
    key: str
    created: float  # when the site was read
    expires: float
    # The page's content. Kept out of `repr`, so that no traceback or log line can quote it.
    payload: bytes | None = field(default=None, repr=False)  # UTF-8 JSON, a byte a letter
    body: bytes | None = field(default=None, repr=False)
    info: BaseModel | None = field(default=None, repr=False)

    @property
    def page(self) -> tuple[int | None, str]:
        return self.session, self.address

    @property
    def size(self) -> int:
        return len(self.payload or b"") + len(self.body or b"")


type _Entries = Mapping[tuple[int | None, str], _Held]


class OpenPages(SQLiteCache):
    """The open pages of one engine. The mapping is replaced, never changed in place, because
    lookups run on worker threads."""

    def __init__(self, settings: CacheSettings, *, clock: Callable[[], float] = time.time) -> None:
        super().__init__(settings=settings, clock=clock)
        self._held: _Entries = {}
        self._release: asyncio.TimerHandle | None = None

    @property
    def held_pages(self) -> int:
        """One for each address of each client."""
        return len({entry.page for entry in self._held.values()})

    def _connect(self, *, shared: bool = False) -> NoReturn:
        raise RuntimeError("An open page is held in memory only")

    def _holding(self) -> bool:
        """Whether this read may put a page here, or be answered from one."""
        limits = self.settings
        return (
            client_session.get() is not None
            and all((limits.open_page_s, limits.open_pages, limits.open_pages_bytes))
            and not self._closed
            and current_job.get() not in _NO_HOLD_JOBS
        )

    def _current(self, key: str, max_age: int | None) -> _Held | None:
        """This client's entry under `key`, while it may still answer."""
        entry, now = self._held.get((client_session.get(), key)), self._clock()
        if entry is None or not self._holding() or now >= entry.expires:
            return None
        return None if max_age is not None and now - entry.created >= max_age else entry

    async def get(self, url: str, options: ScrapeOptions) -> Document | None:
        if not (self._held and self._holding()):
            return None
        if (document := await super().get(url, options)) is None:
            return None
        return document.model_copy(update={"meta": {**document.meta, "open_page": "true"}})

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
        # Every ordinary read passes here: with nothing held there is nothing to replace.
        if storable or self._held:
            await super().put(
                url, options, document, source=source, expires=expires, storable=storable
            )

    def _read[T: BaseModel](
        self, table: Table, key: str, model: type[T], max_age: int | None, alternate: str | None
    ) -> T | None:
        found = [
            entry
            for name in (key, alternate)
            if name is not None and (entry := self._current(name, max_age)) is not None
        ]
        # Newest first, and the asked key on a tie, as the disk cache orders its rows.
        for entry in sorted(found, key=lambda item: (item.created, item.key == key), reverse=True):
            if entry.payload is None:
                continue
            result = model.model_validate_json(entry.payload)
            if entry.key == key or (isinstance(result, Document) and _free_success(result)):
                return result
        return None

    def _input(self, key: str, created: float, max_age: int | None) -> tuple[bytes, float] | None:
        entry = self._current(key, max_age)
        if entry is None or entry.body is None or entry.created != created:
            return None
        return entry.body, entry.expires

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
        if not self._holding():
            return
        session, entries = client_session.get(), self._held

        def held(name: str) -> float | None:
            return found.created if (found := entries.get((session, name))) else None

        if _overtaken(held, key, siblings, created):
            return
        address = normalize_url(_Address.model_validate_json(payload).url, keep_route=True)
        # Never longer than the disk cache would answer with it (stock, weather alerts).
        expires = created + min(ttl, self.settings.open_page_s)
        entry = _Held(
            session, address, key, created, expires, payload=payload.encode(), body=source
        )
        self._add(entry, replaced=frozenset(sibling.key for sibling in siblings))

    async def _forget(self, key: str, siblings: tuple[_Sibling, ...], created: float) -> None:
        """A newer reading that is not held replaces every client's older copy of it."""
        keys = {key, *(sibling.key for sibling in siblings)}
        self._keep(
            {
                name: entry
                for name, entry in self._held.items()
                if entry.key not in keys or entry.created >= created
            }
        )

    def hold_file(
        self, url: str, key: str, info: BaseModel, body: bytes, fetched_at: datetime
    ) -> None:
        """A downloaded data file, for the next row query about it (engine/table/read.py)."""
        if not self._holding():
            return
        created = fetched_at.timestamp()
        address = normalize_url(url, keep_route=True)
        expires = created + self.settings.open_page_s
        self._add(_Held(client_session.get(), address, key, created, expires, body=body, info=info))

    def file[T: BaseModel](
        self, key: str, kind: type[T], max_age: int | None
    ) -> tuple[T, bytes] | None:
        entry = self._current(key, max_age)
        if entry is None or entry.body is None or not isinstance(entry.info, kind):
            return None
        return entry.info, entry.body

    def release(self, url: str) -> None:
        """A reload: this client's copy of the address goes before the site is asked."""
        page = client_session.get(), normalize_url(url, keep_route=True)
        self._keep({name: entry for name, entry in self._held.items() if entry.page != page})

    async def close(self) -> None:
        await super().close()
        self._keep({})

    def _add(self, entry: _Held, *, replaced: frozenset[str] = frozenset()) -> None:
        current = self._held.get((entry.session, entry.key))
        if current is not None and current.created > entry.created:
            return  # A read that began earlier finished after a newer one.
        if entry.size > self.settings.open_pages_bytes:
            return  # Making room for it would empty the hold and still not fit it.
        kept = {
            name: other
            for name, other in self._held.items()
            # Only older siblings go: a view made from a download shares its age.
            if other.session != entry.session
            or other.key not in replaced
            or other.created >= entry.created
        }
        self._keep({**kept, (entry.session, entry.key): entry})

    def _keep(self, entries: _Entries) -> None:
        """Drop what has expired, then the oldest pages over either bound."""
        now = self._clock()
        live = {name: entry for name, entry in entries.items() if now < entry.expires}
        while live and (
            len({entry.page for entry in live.values()}) > self.settings.open_pages
            or sum(entry.size for entry in live.values()) > self.settings.open_pages_bytes
        ):
            oldest = min(live.values(), key=lambda entry: entry.created).page
            live = {name: entry for name, entry in live.items() if entry.page != oldest}
        self._held = live
        self._schedule()

    def _schedule(self) -> None:
        """Release on time, whether or not anything reads again."""
        if self._release is not None:
            self._release.cancel()
            self._release = None
        if not self._held:
            return
        delay = max(0.0, min(entry.expires for entry in self._held.values()) - self._clock())
        # An empty context: the timer must not keep a request's values alive.
        loop = asyncio.get_running_loop()
        self._release = loop.call_later(delay, self._expire, context=Context())

    def _expire(self) -> None:
        self._release = None
        self._keep(self._held)
