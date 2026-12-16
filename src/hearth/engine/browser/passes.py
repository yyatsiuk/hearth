"""Passes: the cookies a site set once a person passed its check in the unlock window.

Cookie values are credentials. They live only in ``$HEARTH_HOME/passes.json`` (mode 0600)
and in a scrape's throwaway browser context: never in a Document, the cache, a log line, an
error message or a repr. Every change is a locked read-modify-write and an atomic replace,
so several hearth processes can share one home.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import stat
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal, cast
from urllib.parse import urlsplit

from hearth.config import paths
from hearth.system.files import make_private, open_nofollow, sync_directory, unlink
from hearth.system.files import replace as replace_file
from hearth.system.locks import lock
from hearth.text.urls import log_host, with_https

log = logging.getLogger(__name__)
_PASS_ROW = {"operation": "passes"}

# The cookies check vendors set to remember a passed check (Cloudflare, DataDome,
# PerimeterX). When one is present its expiry is the pass's: the rest only ride along.
CHECK_COOKIES = frozenset({"cf_clearance", "datadome", "_px2", "_px3", "_pxhd"})
# A pass made only of session cookies has no expiry of its own; a browser session rarely
# outlives a day, so neither does the pass after its last refresh.
SESSION_LIFETIME_S = 24 * 3600
# A refresh that changes no cookie only records the use; once a minute is enough for
# `hearth passes`, and a crawl of a passed site does not rewrite the file for every page.
_USE_RECORD_S = 60.0
_VERSION = 1
_MAX_BYTES = 1024 * 1024
type SameSite = Literal["Strict", "Lax", "None"]
_SAME_SITE: frozenset[str] = frozenset({"Strict", "Lax", "None"})


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return True


def site_of(target: str) -> str:
    """The site a pass is stored under: the URL's host, lower case, or a bare host as given."""
    url = with_https(target)
    host = urlsplit(url).hostname if "://" in url else target.split("/", 1)[0]
    return (host or "").lower().rstrip(".")


def domain_match(host: str, cookie_domain: str) -> bool:
    """RFC 6265 5.1.3: would a cookie for ``cookie_domain`` be sent to ``host``."""
    host, domain = host.lower().rstrip("."), cookie_domain.lower().lstrip(".").rstrip(".")
    if not host or not domain:
        return False
    if host == domain:
        return True
    return not _is_ip(host) and not _is_ip(domain) and host.endswith("." + domain)


def related(host: str, other: str) -> bool:
    """The same host, or one is a subdomain of the other (www.a.org and a.org)."""
    return domain_match(host, other) or domain_match(other.lstrip("."), host)


@dataclass(frozen=True, slots=True)
class StoredCookie:
    name: str
    value: str = field(repr=False)
    # As Chrome reports it: a leading dot marks a domain cookie, none a host-only cookie.
    domain: str
    path: str = "/"
    expires: float = -1.0  # seconds since the epoch; -1 marks a session cookie
    http_only: bool = False
    secure: bool = False
    same_site: SameSite = "Lax"
    # The top-level site a partitioned (CHIPS) cookie belongs to, as Chrome reports it.
    # Cloudflare's cf_clearance is partitioned; it goes back under the same partition.
    partition_key: str | None = None
    # The second half of Chrome's partition key, as Playwright reports it. Measured
    # 2026-11-17: a fresh context sent a partitioned cookie again only when both halves were
    # put back; with the site alone it was stored and never sent.
    cross_site_ancestor: bool | None = None

    def expired(self, now: float) -> bool:
        return 0 < self.expires <= now

    def to_browser(self) -> dict[str, Any]:
        """The shape Playwright's ``BrowserContext.add_cookies`` accepts."""
        cookie: dict[str, Any] = {
            "name": self.name,
            "value": self.value,
            "domain": self.domain,
            "path": self.path,
            "expires": self.expires,
            "httpOnly": self.http_only,
            "secure": self.secure,
            "sameSite": self.same_site,
        }
        if self.partition_key:
            cookie["partitionKey"] = self.partition_key
            if self.cross_site_ancestor is not None:
                cookie["_crHasCrossSiteAncestor"] = self.cross_site_ancestor
        return cookie

    def to_json(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "value": self.value,
            "domain": self.domain,
            "path": self.path,
            "expires": self.expires,
            "http_only": self.http_only,
            "secure": self.secure,
            "same_site": self.same_site,
            "partition_key": self.partition_key,
            "cross_site_ancestor": self.cross_site_ancestor,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> StoredCookie:
        return cls(
            name=_text(data["name"]),
            value=_text(data["value"]),
            domain=_text(data["domain"]),
            path=_text(data.get("path", "/")),
            expires=float(data.get("expires", -1)),
            http_only=bool(data.get("http_only", False)),
            secure=bool(data.get("secure", False)),
            same_site=_same_site(data.get("same_site")),
            partition_key=_partition(data.get("partition_key")),
            cross_site_ancestor=_flag(data.get("cross_site_ancestor")),
        )

    @classmethod
    def from_browser(cls, cookie: Mapping[str, Any]) -> StoredCookie | None:
        """A cookie from Playwright's ``BrowserContext.cookies``; None when it cannot be kept."""
        try:
            return cls(
                name=_text(cookie["name"]),
                value=_text(cookie["value"]),
                domain=_text(cookie["domain"]),
                path=_text(cookie.get("path", "/")),
                expires=float(cookie.get("expires", -1)),
                http_only=bool(cookie.get("httpOnly", False)),
                secure=bool(cookie.get("secure", False)),
                same_site=_same_site(cookie.get("sameSite")),
                partition_key=_partition(cookie.get("partitionKey")),
                cross_site_ancestor=_flag(cookie.get("_crHasCrossSiteAncestor")),
            )
        except (KeyError, TypeError, ValueError):
            return None


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("Expected a string")
    return value


def _flag(value: object) -> bool | None:
    return value if isinstance(value, bool) else None


def _partition(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _same_site(value: object) -> SameSite:
    return cast(SameSite, value if value in _SAME_SITE else "Lax")


def site_cookies(
    cookies: Iterable[Mapping[str, Any]], hosts: Iterable[str], now: float
) -> tuple[StoredCookie, ...]:
    """Keep the cookies belonging to these hosts; third-party cookies are dropped."""
    wanted = tuple(hosts)
    kept: dict[tuple[str, str, str, str | None], StoredCookie] = {}
    for raw in cookies:
        cookie = StoredCookie.from_browser(raw)
        if cookie is None or cookie.expired(now) or not cookie.name:
            continue
        if any(related(host, cookie.domain) for host in wanted):
            kept[(cookie.name, cookie.domain, cookie.path, cookie.partition_key)] = cookie
    return tuple(kept.values())


def pass_expiry(cookies: Iterable[StoredCookie], refreshed: float) -> float:
    cookies = tuple(cookies)
    checks = [c.expires for c in cookies if c.name in CHECK_COOKIES and c.expires > 0]
    if checks:
        return min(checks)
    persistent = [c.expires for c in cookies if c.expires > 0]
    return max(persistent) if persistent else refreshed + SESSION_LIFETIME_S


def _same_cookies(left: Iterable[StoredCookie], right: Iterable[StoredCookie]) -> bool:
    return set(left) == set(right)


@dataclass(frozen=True, slots=True)
class Pass:
    site: str
    # The unlocked URL's host and the host the page ended on (a redirect to www, say).
    hosts: tuple[str, ...]
    created: float
    refreshed: float
    expires: float
    cookies: tuple[StoredCookie, ...] = field(repr=False)
    last_used: float | None = None

    def applies_to(self, host: str) -> bool:
        domains = (*self.hosts, *(cookie.domain for cookie in self.cookies))
        return any(related(host, domain) for domain in domains)

    def sent_to(self, url: str) -> bool:
        """Whether a stored cookie's host, path and transport match the check page."""
        target = urlsplit(url if "://" in url else f"https://{url}")
        host, path = (target.hostname or "").rstrip("."), target.path or "/"
        for cookie in self.cookies:
            if cookie.secure and target.scheme != "https":
                continue
            if cookie.domain.startswith("."):
                if not domain_match(host, cookie.domain):
                    continue
            elif host != cookie.domain.lower().rstrip("."):
                continue
            # A path prefix matches through a slash boundary: /shop does not cover /shops.
            if path == cookie.path or path.startswith(cookie.path.removesuffix("/") + "/"):
                return True
        return False

    def to_json(self) -> dict[str, Any]:
        return {
            "site": self.site,
            "hosts": list(self.hosts),
            "created": self.created,
            "refreshed": self.refreshed,
            "expires": self.expires,
            "last_used": self.last_used,
            "cookies": [cookie.to_json() for cookie in self.cookies],
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> Pass:
        last_used = data.get("last_used")
        return cls(
            site=_text(data["site"]),
            hosts=tuple(_text(host) for host in data.get("hosts", [data["site"]])),
            created=float(data["created"]),
            refreshed=float(data["refreshed"]),
            expires=float(data["expires"]),
            cookies=tuple(StoredCookie.from_json(c) for c in data["cookies"]),
            last_used=float(last_used) if last_used is not None else None,
        )


def _prune(passes: Iterable[Pass], now: float) -> tuple[Pass, ...]:
    kept = []
    for item in passes:
        cookies = tuple(c for c in item.cookies if not c.expired(now))
        if cookies and item.expires > now:
            kept.append(replace(item, cookies=cookies))
    return tuple(kept)


class PassStore:
    """The pass file. Methods block on file I/O; call them through ``asyncio.to_thread``."""

    def __init__(self, path: Path | None = None, *, clock: Callable[[], float] = time.time):
        self._path = path
        self._clock = clock
        self._thread_lock = threading.Lock()
        self._memo: tuple[tuple[str, int, int, int], tuple[Pass, ...]] | None = None

    def __repr__(self) -> str:
        return f"PassStore({self.path})"

    @property
    def path(self) -> Path:
        # Resolved per call: tests and the daemon set HEARTH_HOME after import.
        return self._path if self._path is not None else paths().home / "passes.json"

    def list(self) -> tuple[Pass, ...]:
        return _prune(self._read(), self._clock())

    def for_host(self, host: str) -> tuple[Pass, ...]:
        return tuple(item for item in self.list() if item.applies_to(host))

    def created_after(self, host: str, when: float) -> bool:
        return any(item.created > when for item in self.for_host(host))

    def save(self, site: str, hosts: Iterable[str], cookies: Iterable[StoredCookie]) -> Pass:
        """Store a new pass for ``site``, replacing any earlier one."""
        now = self._clock()
        cookies = tuple(cookies)
        if not cookies:
            raise ValueError("A pass needs at least one cookie")
        made = Pass(
            site=site,
            hosts=tuple(dict.fromkeys((site, *hosts))),
            created=now,
            refreshed=now,
            expires=pass_expiry(cookies, now),
            cookies=cookies,
        )
        with self._locked() as current:
            self._write((*(p for p in current if p.site != site), made))
        log.info({**_PASS_ROW, "event": "saved", "site": log_host(site), "cookies": len(cookies)})
        return made

    def refresh(self, used: Pass, cookies: Iterable[Mapping[str, Any]]) -> Pass | None:
        """Replace a used pass's cookies with what the site left in the context.

        The context started with every stored cookie, so one missing afterwards was deleted
        or expired by the site. A pass removed meanwhile (stale, forgotten) stays removed.
        """
        now = self._clock()
        kept = site_cookies(cookies, used.hosts, now)
        with self._locked() as current:
            existing = next(
                (p for p in current if p.site == used.site and p.created == used.created), None
            )
            if existing is None:
                return None
            others = tuple(p for p in current if p is not existing)
            if not kept:
                self._write(others)
                log.info({**_PASS_ROW, "event": "emptied", "site": log_host(used.site)})
                return None
            if (
                _same_cookies(kept, existing.cookies)
                and existing.last_used is not None
                and now - existing.last_used < _USE_RECORD_S
            ):
                return existing
            updated = replace(
                existing,
                cookies=kept,
                refreshed=now,
                last_used=now,
                expires=pass_expiry(kept, now),
            )
            self._write((*others, updated))
            return updated

    def remove(self, site: str, created: float | None = None) -> bool:
        with self._locked() as current:
            kept = tuple(
                p
                for p in current
                if not (p.site == site and (created is None or p.created == created))
            )
            if len(kept) == len(current):
                return False
            self._write(kept)
        log.info({**_PASS_ROW, "event": "removed", "site": log_host(site)})
        return True

    def forget(self, target: str) -> tuple[str, ...]:
        """Remove the pass stored for a site or URL, and any other that applies to its host."""
        host = site_of(target)
        with self._locked() as current:
            gone = tuple(p for p in current if p.site == host or p.applies_to(host))
            if gone:
                self._write(tuple(p for p in current if p not in gone))
        return tuple(p.site for p in gone)

    def forget_all(self) -> int:
        with self._locked() as current:
            if current:
                self._write(())
        return len(current)

    @contextmanager
    def _locked(self) -> Iterator[tuple[Pass, ...]]:
        """Hold the cross-process lock across a read-modify-write."""
        path = self.path
        path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = path.with_name(path.name + ".lock")
        with self._thread_lock:
            descriptor = open_nofollow(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
            try:
                lock(descriptor)
                yield _prune(self._read(), self._clock())
            finally:
                os.close(descriptor)  # closing releases the flock

    def _read(self) -> tuple[Pass, ...]:
        path = self.path
        try:
            descriptor = open_nofollow(path, os.O_RDONLY)
        except FileNotFoundError:
            return ()
        except OSError as exc:
            log.warning({**_PASS_ROW, "event": "unreadable", "reason": type(exc).__name__})
            return ()
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_BYTES:
                log.warning({"operation": "passes", "event": "refused_file"})
                return ()
            stamp = (str(path), info.st_ino, info.st_size, info.st_mtime_ns)
            memo = self._memo
            if memo is not None and memo[0] == stamp:
                return memo[1]
            raw = stream.read(_MAX_BYTES + 1)
        try:
            data = json.loads(raw)
            if data.get("version") != _VERSION:
                raise ValueError("Unknown pass file version")
            passes = tuple(Pass.from_json(item) for item in data["passes"])
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            # Only the exception type: a message could quote a cookie value.
            log.warning({"operation": "passes", "event": "invalid", "reason": type(exc).__name__})
            return ()
        self._memo = (stamp, passes)
        return passes

    def _write(self, passes: Iterable[Pass]) -> None:
        path = self.path
        payload = json.dumps(
            {"version": _VERSION, "passes": [item.to_json() for item in passes]},
            indent=1,
            sort_keys=True,
        ).encode()
        descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".passes-", suffix=".tmp")
        try:
            make_private(descriptor)
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            replace_file(temporary, path)
        except BaseException:
            unlink(temporary, missing_ok=True)
            raise
        sync_directory(path.parent)
        self._memo = None


# The engine's default store. Evals construct their engine with ``passes=None``.
HOME_PASSES = PassStore()
