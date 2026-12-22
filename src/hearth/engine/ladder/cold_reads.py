"""Callers that ask for one cold page together: one reads it, the others wait for its cache write.

Two ordinary reads of one uncached page that start together each pay for the page and its host
slot, and the second often runs out its deadline queued behind the first. Here the first caller
(the leader) reads. The rest (followers) wait for it to finish, then run the same cache check
every later caller runs. A follower never receives the leader's document directly, so the
leader's cache rules (a timeout, a block, a record that expired) bind it exactly as they bind a
caller who comes later. A `no-store` reading is in no cache; a follower from the leader's named
session finds it in the page held open (cache/open_pages.py), and any other follower reads it.

Only the plainest reads take part (`cold_key`). The wait is the caller's own queue time, bounded
by its own deadline; a follower woken by a leader that stored nothing reads the page itself.
"""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import NamedTuple
from urllib.parse import urlsplit

from hearth.engine.ladder.signed_in import after_check
from hearth.models import ScrapeOptions
from hearth.reading.focus import current_focus, named_pdf_query, table_export, table_preview
from hearth.request_context import (
    checking_page_date,
    copies_allowed,
    copy_excluded_hosts,
    current_job,
    feed_cap,
    glancing,
    host_place,
    original_redirect,
    standing_in,
)


class ColdKey(NamedTuple):
    """What makes two reads the same read: the address, what is asked of it and the route."""

    url: str
    options: ScrapeOptions
    partition: str


# The reads this task is leading. A read the leader's own ladder starts for the same page (a
# comparison, a recovery read) must not wait for the read that is waiting for it.
_leading: ContextVar[frozenset[ColdKey]] = ContextVar("hearth_cold_leading", default=frozenset())


def cold_key(url: str, options: ScrapeOptions, partition: str) -> ColdKey | None:
    """The key of a read that may wait for another's cache write, or None for any other read.

    A read is shared only when it is an ordinary anonymous read of the page as a whole. Each
    exclusion keeps a read apart from callers whose cached reading would differ or must not be
    reused. The time limit is not part of the key: it changes no reading and is each caller's own.
    """
    if options.fresh or options.screenshots or options.max_age_s is not None:
        return None  # asks for a newer reading than the cache holds, or for files written per read
    parts = urlsplit(url)
    if parts.username is not None or parts.password is not None:
        return None  # an address that carries its own credentials is no one else's read
    if not _ordinary():
        return None
    return ColdKey(url, options.model_copy(update={"timeout_s": None}), partition)


def _ordinary() -> bool:
    """No part of this call's context narrows, redirects or personalizes what it reads."""
    return (
        current_job.get() == "scrape"
        and not glancing.get()
        and standing_in.get() is None
        and host_place.get() is None
        and copies_allowed.get()
        and original_redirect.get() is None
        and not copy_excluded_hosts.get()
        and feed_cap.get() is None
        and not checking_page_date.get()
        and current_focus.get() is None  # a row, field or page-window projection
        and table_export.get() is None
        and not table_preview.get()
        and not named_pdf_query.get()
        and after_check.get() is None  # a read made on the person's behalf in their own browser
    )


class Place:
    """One caller's place in a cold read: it leads, follows an open read, or stands apart."""

    __slots__ = ("_ahead",)

    def __init__(self, ahead: asyncio.Event | None = None) -> None:
        self._ahead = ahead

    @property
    def behind(self) -> bool:
        """Whether another caller was already reading this page when this one asked."""
        return self._ahead is not None

    async def leader_done(self) -> None:
        """Wait until the leader has finished: stored its reading, failed, or been cancelled.

        Returns at once for a caller that is not behind one. Cancelling or timing out the
        waiting caller leaves the leader and the other followers untouched.
        """
        if self._ahead is not None:
            await self._ahead.wait()


APART = Place()


class ColdReads:
    """The open cold reads of one engine, by key. Holds an entry only while its leader reads."""

    def __init__(self) -> None:
        self._open: dict[ColdKey, asyncio.Event] = {}

    def __len__(self) -> int:
        return len(self._open)

    @contextmanager
    def enter(self, key: ColdKey | None) -> Generator[Place]:
        """Take a place before the cache check, so a leader that finishes between that check and
        the wait still wakes this caller. The first caller leads until the block ends, however it
        ends; the others get a place behind it. Nothing here awaits, so nothing can interleave."""
        if key is None or key in _leading.get():
            yield APART
            return
        if (ahead := self._open.get(key)) is not None:
            yield Place(ahead)
            return
        done = asyncio.Event()
        self._open[key] = done
        token = _leading.set(_leading.get() | {key})
        try:
            yield APART
        finally:
            _leading.reset(token)
            del self._open[key]
            done.set()  # after the leader's write, or its failure: followers check the cache
