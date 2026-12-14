"""Logged-out, serial public HTTP. Check each redirect and pin its checked address."""

import contextlib
import hashlib
import ipaddress
import json
import math
import os
import shutil
import socket
import subprocess
import time
import tomllib
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from urllib.parse import urljoin, urlsplit

from evals.capability.overlap import key
from evals.neutral.sample import external, write_private

BROWSER_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def request_headers(posting: bool, headers: dict[str, str]) -> list[str]:
    """curl -H arguments: the caller's headers, and a JSON content type for a POST without one."""
    own = (
        []
        if not posting or any(k.lower() == "content-type" for k in headers)
        else ["Content-Type: application/json"]
    )
    return [arg for line in own + [f"{k}: {v}" for k, v in headers.items()] for arg in ("-H", line)]


# curl could not connect (7) or timed out (28). Either may be the whole network, so the host
# counts as unreachable only when a plain TCP connection to it fails and one to a public
# resolver succeeds. No HTTP request is sent to the resolver.
_NO_ANSWER = frozenset({7, 28})
ONLINE_PROBE = ("1.1.1.1", 443)
# A name that always resolves when DNS works. If it fails too, DNS is down, not the candidate.
DNS_PROBE = "one.one.one.one"
CONNECT_TIMEOUT_S = 10.0


def resolves(name: str) -> bool:
    try:
        return bool(socket.getaddrinfo(name, 443))
    except OSError:
        return False


def reachable(ip: str, port: int) -> bool:
    try:
        with socket.create_connection((ip, port), timeout=CONNECT_TIMEOUT_S):
            return True
    except OSError:
        return False


class Reject(Exception):
    """A fixed, public rejection category. Never include source content or addresses."""

    def __init__(self, reason: str, *, plain_status: int | None = None) -> None:
        super().__init__(reason)
        self.plain_status = plain_status


class PoolError(RuntimeError):
    """Acquisition failed. Do not silently replace a broken source with another pool."""


class CatalogueUnusable(PoolError):
    """data.gov.au's R4 frame can no longer be read: its count collapsed or its pages fail.
    A full R4 or T1 data slot then continues from the frozen reserve (data_b3.py)."""


class QuotaError(PoolError):
    """The request host asked the run to pause."""


class TooManyRequests(QuotaError):
    """The host answered HTTP 429. A provider or index reply pauses the draw as a quota; a
    candidate page's own 429 counts as its failed download (pools.LiveSource._snap)."""


# HTTP 403 whose headers say the host is rate limiting. The page's own reply uses this
# exact text; pools turns that reply into the candidate's pause and leaves any other
# QuotaError as a provider pause.
PAGE_RATE_LIMIT = "provider quota exhausted; wait for its reset before resuming"


def page_rate_limit(error: BaseException) -> bool:
    """The candidate page answered 429, or 403 with rate-limit headers."""
    return isinstance(error, TooManyRequests) or (
        isinstance(error, QuotaError) and str(error) == PAGE_RATE_LIMIT
    )


class DownloadFailed(PoolError):
    """A transfer failed, timed out or met a server error. It may recover, so the draw pauses;
    a candidate whose own download keeps failing is rejected after a bounded wait (sample.py)."""


class RenderFailed(PoolError):
    """Chromium could not render a page. A candidate's own page then goes to a person
    (pools.py); a model's proposed page is judged without its title and heading (grade_model)."""


@dataclass(frozen=True)
class Page:
    url: str
    status: int
    headers: dict[str, str]
    body: bytes

    def json(self) -> Any:
        return json.loads(self.body)


@dataclass(frozen=True)
class Rules:
    denied: tuple[str, ...]
    overlaps: frozenset[bytes]
    intervals: tuple[tuple[str, float], ...] = ()
    limits: tuple[tuple[str, int], ...] = ()
    default_limit: int = 2
    default_interval: float = 1.0

    def __post_init__(self) -> None:
        if any(n < 1 for n in [self.default_limit, *(n for _, n in self.limits)]):
            raise ValueError("invalid machine policy concurrency")
        if any(
            not math.isfinite(n) or n < 0
            for n in [self.default_interval, *(n for _, n in self.intervals)]
        ):
            raise ValueError("invalid machine policy pacing")

    def concurrency(self, host: str) -> int:
        return min(
            [
                2,
                self.default_limit,
                *(n for h, n in self.limits if host == h or host.endswith("." + h)),
            ]
        )

    def interval(self, host: str) -> float:
        return max(
            [
                1.0,
                self.default_interval,
                *(s for h, s in self.intervals if host == h or host.endswith("." + h)),
            ]
        )

    @classmethod
    def read(cls, overlaps: frozenset[bytes]) -> "Rules":
        file = Path(os.getenv("HEARTH_POLICY_FILE", "~/.config/hearth/policy.toml")).expanduser()
        denied = []
        intervals = []
        limits = []
        defaults: dict[str, Any] = {}
        if file.exists() or "HEARTH_POLICY_FILE" in os.environ:
            if file.is_symlink() or not file.is_file():
                raise ValueError("invalid machine policy file")
            doc = tomllib.loads(file.read_text())
            if set(doc) - {"policy", "policy_defaults"}:
                raise ValueError("unsupported machine policy structure")
            defaults = doc.get("policy_defaults", {})
            for rule in doc.get("policy", []):
                host = rule["host"].encode("idna").decode().lower().rstrip(".")
                if not host or any(
                    not label or not all(c.isalnum() or c == "-" for c in label)
                    for label in host.split(".")
                ):
                    try:
                        host = str(ipaddress.ip_address(host))
                    except ValueError:
                        raise ValueError("invalid machine policy host") from None
                if rule.get("deny") or rule.get("egress") not in (None, "direct"):
                    denied.append(host)
                denied.extend(sub.lower() + "." + host for sub in rule.get("deny_subdomains", []))
                limits.append((host, int(rule.get("max_concurrency", 2))))
                intervals.append((host, float(rule.get("min_interval_s", 0))))
        return cls(
            tuple(denied),
            overlaps,
            tuple(intervals),
            tuple(limits),
            int(defaults.get("default_max_concurrency", 2)),
            float(defaults.get("default_min_interval_s", 1))
            + float(defaults.get("default_jitter_s", 0)),
        )

    def check(self, url: str) -> str:
        try:
            parts = urlsplit(url)
            host = (parts.hostname or "").encode("idna").decode().lower().rstrip(".")
            if (
                parts.scheme not in ("http", "https")
                or not host
                or parts.username is not None
                or parts.password is not None
                or parts.port not in (None, 80, 443)
                or any(c.isspace() or ord(c) < 32 or c == "\\" for c in url)
            ):
                raise Reject("ineligible address")
        except (ValueError, UnicodeError):
            raise Reject("ineligible address") from None
        if any(host == d or host.endswith("." + d) for d in self.denied):
            raise Reject("machine policy")
        if key(url) in self.overlaps:
            raise Reject("overlap")
        return host


# A slow server that keeps sending finishes; one that stalls fails. NIST served a 7.5 MB PDF
# at 78 KB/s (95 s) on 2026-12-10, and the old 45 s cap failed every long one. tsapps.nist.gov
# took 61 s to send a PDF's first byte, so a stall is 150 s without 10 KB/s.
MAX_TRANSFER_S = 300
MIN_SPEED_BPS = 10_000
STALL_S = 150


@dataclass(frozen=True)
class Patience:
    """curl's whole-transfer limit and how long it may go without MIN_SPEED_BPS."""

    max_transfer_s: int
    stall_s: int


DEFAULT_PATIENCE = Patience(MAX_TRANSFER_S, STALL_S)

# Documented API limits that are stricter than the default plain-HTTP floor. arXiv's API terms
# ask for one request every three seconds; at two seconds the draw met HTTP 429 (2026-12-07).
# GitHub allows 10 unauthenticated searches a minute per address, shared with other clients on
# that address; the R7 frame pages through its search, so it takes at most 8.
API_INTERVALS: dict[str, float] = {"export.arxiv.org": 3.0, "api.github.com": 7.5}


def plain_interval(host: str, rules: Rules) -> float:
    """Seconds between plain-HTTP requests to one host."""
    return max(2.0, API_INTERVALS.get(host, 0.0), rules.interval(host))


JSON = "application/json"


type Clock = Callable[[], datetime]


def utc_now() -> datetime:
    return datetime.now(UTC)


def modified(path: Path) -> datetime:
    """When a file was last written. A cache file is written once, when its reply arrives."""
    return datetime.fromtimestamp(path.stat().st_mtime, UTC)


def fetched_at(record: list[Any], meta: Path) -> datetime:
    """When a cached reply was fetched: [status, headers, time], or [status, headers] before
    fetch times were recorded, whose file time is the fetch time because nothing rewrites it."""
    return datetime.fromisoformat(record[2]) if len(record) > 2 else modified(meta)


def player_entry(url: str, data: bytes) -> str | None:
    """The cache entry of a YouTube API request: only the parts that identify one video's reply.

    yt-dlp 2026.11.23 builds the body in _video.py (_extract_player_response) from the client's
    ytcfg context (_base.py _extract_context). The video ID, the client's name, version and
    language and the client's player params are the same in every session. The rest varies:
    visitorData and the other ytcfg context (configInfo, remoteHost, deviceExperimentId,
    rolloutToken), the player build's signatureTimestamp, encryptedHostFlags, a poToken, and
    the X-Goog-Visitor-Id header. A body that names no video is never cached.
    """
    try:
        body = json.loads(data)
    except ValueError:
        return None
    if not isinstance(body, dict) or not isinstance(body.get("videoId"), str):
        return None
    context = body.get("context")
    client = context.get("client") if isinstance(context, dict) else None
    client = client if isinstance(client, dict) else {}
    parts = urlsplit(url)
    stable = {
        "endpoint": f"{parts.scheme}://{parts.hostname}{parts.path}",
        "video": body["videoId"],
        "params": body.get("params"),
        "client": [client.get(k) for k in ("clientName", "clientVersion", "hl")],
    }
    return json.dumps(stable, sort_keys=True)


def rate_limited(headers: Mapping[str, str], body: bytes = b"") -> bool:
    """A reply that reports a rate limit or an exhausted quota. It pauses the draw, never
    rejects a candidate: a Retry-After header, no requests remaining, or "rate limit" in the
    body (GitHub's secondary limit says so only in the body)."""
    return (
        "retry-after" in headers
        or headers.get("x-ratelimit-remaining") == "0"
        or b"rate limit" in body.lower()
    )


def redirected(page: Page) -> bool:
    return page.status in (301, 302, 303, 307, 308) and "location" in page.headers


def json_reply(page: Page) -> bool:
    """A 200 whose body parses as JSON. OSTI.GOV sometimes answers XML or HTTP 400 instead."""
    if page.status != 200:
        return False
    try:
        page.json()
    except ValueError:
        return False
    return True


class Network:
    """Save public indexes byte-for-byte privately. Only explicit refresh bypasses replay."""

    def __init__(
        self, root: Path, rules: Rules, *, clock: Clock = utc_now, cache_only: bool = False
    ) -> None:
        self.root = external(root)
        if self.root.is_relative_to((Path.home() / ".hearth").resolve()):
            raise ValueError("choose a separate bench home")
        self.cache_only = cache_only
        if not cache_only:
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.rules = rules
        self.clock = clock
        self.last: dict[str, float] = {}
        # Cache writes waiting for their held block to end; see held().
        self._held: list[list[tuple[Path, Path, Page, datetime]]] = []
        # Fetch times of the replies, renders and files read inside observing() blocks.
        self._observers: list[list[datetime]] = []
        # Benchmark 3: a transfer that fails while the internet answers is this host's failure,
        # so the candidate is rejected instead of paused. Set by the draw.
        self.online_failure_rejects = False

    @contextlib.contextmanager
    def observing(self) -> Iterator[list[datetime]]:
        """Collect when each reply, render or file read in this block was fetched.

        A cached read reports its recorded fetch time and a live read the current time, so a
        resumed draw dates replayed evidence exactly as the uninterrupted draw did.
        """
        seen: list[datetime] = []
        self._observers.append(seen)
        try:
            yield seen
        finally:
            self._observers.pop()

    def saw(self, when: datetime) -> None:
        for seen in self._observers:
            seen.append(when)

    @contextlib.contextmanager
    def held(self) -> Iterator[None]:
        """Cache the replies fetched in this block only if it ends without stopping the draw.

        A resumed draw replays cached replies, so a cached reply that stopped the draw would stop
        every resume. A rejection is the candidate's own property and keeps its replies. Blocks
        nest: an inner block that ends passes its replies to the enclosing one.
        """
        self._held.append([])
        try:
            yield
        except Reject:
            self._release()
            raise
        except BaseException:
            self._held.pop()
            raise
        self._release()

    def _release(self) -> None:
        replies = self._held.pop()
        if self._held:
            self._held[-1].extend(replies)
            return
        for path, meta, page, fetched in replies:
            self._write(path, meta, page, fetched)

    def _store(self, path: Path, meta: Path, page: Page, fetched: datetime) -> None:
        if self._held:
            self._held[-1].append((path, meta, page, fetched))
        else:
            self._write(path, meta, page, fetched)

    @staticmethod
    def _write(path: Path, meta: Path, page: Page, fetched: datetime) -> None:
        write_private(path, page.body)
        record = [page.status, page.headers, fetched.isoformat()]
        write_private(meta, json.dumps(record).encode())

    def _cached(self, url: str, path: Path, meta: Path, limit: int | None) -> Page:
        record = json.loads(meta.read_text())
        body = path.read_bytes()
        if limit is not None and len(body) > limit:
            raise Reject("file too large")
        self.saw(fetched_at(record, meta))
        return Page(url, record[0], record[1], body)

    def has(self, url: str) -> bool:
        """Whether a plain get of url would replay a cached reply instead of fetching it."""
        path = self.root / "http" / hashlib.sha256(url.encode()).hexdigest()
        return path.with_suffix(".json").is_file()

    def get(
        self,
        url: str,
        *,
        cache: bool = True,
        limit: int = 150_000_000,
        browser_ua: bool = False,
        expect_json: bool = False,
        agent: str | None = None,
        patience: Patience | None = None,
    ) -> Page:
        """agent names the client to an API that asks for it; the cache entry ignores it.

        patience replaces the transfer and stall limits for one slow index request; candidate
        downloads keep the defaults."""
        # A JSON request names its format, so it is a different cache entry from the plain URL.
        asked = {"Accept": JSON} if expect_json else {}
        for _ in range(11):
            host = self.rules.check(url)
            cache_dir = "browser-ua-http" if browser_ua else "http"
            entry = url + "".join(f"\n{k}: {v}" for k, v in asked.items())
            path = self.root / cache_dir / hashlib.sha256(entry.encode()).hexdigest()
            meta = path.with_suffix(".json")
            if cache and meta.is_file():
                page = self._cached(url, path, meta, limit)
            elif self.cache_only:
                raise PoolError("missing cached index reply for draw replay")
            else:
                fetched = self.clock()
                named = asked | ({"User-Agent": agent} if agent else {})
                # Only a slow index page names its patience; every other request keeps the defaults.
                page = (
                    self._curl(
                        url, host, limit, browser_ua=browser_ua, headers=named, patience=patience
                    )
                    if patience
                    else self._curl(url, host, limit, browser_ua=browser_ua, headers=named)
                )
                if expect_json and not redirected(page) and not json_reply(page):
                    raise PoolError(
                        f"index answered HTTP {page.status} without JSON; retry with the same seed"
                    )
                if cache:
                    self._store(path, meta, page, fetched)
                self.saw(fetched)
            if redirected(page):
                url = urljoin(url, page.headers["location"])
            else:
                return page
        raise Reject("redirect loop")

    def pdf(self, url: str, fresh: bool) -> Path:
        # No size ceiling on B2. curl streams to a private on-disk file and pdfplumber opens it.
        original = url
        output = (
            self.root
            / ("refreshed-pdf" if fresh else "pdf")
            / hashlib.sha256(url.encode()).hexdigest()
        )
        if fresh:
            output = output.with_suffix(f".{time.time_ns()}")
        output.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        # The download's fetch time; a file cached before it was recorded uses its file time.
        stamp = output.with_suffix(".json")
        self.rules.check(url)
        if output.exists() and not fresh:
            self.saw(
                datetime.fromisoformat(json.loads(stamp.read_text())["fetched_at"])
                if stamp.is_file()
                else modified(output)
            )
            return output
        fetched = self.clock()
        for _ in range(11):
            host = self.rules.check(url)
            page = self._curl(url, host, None, sink=output)
            if page.status in (301, 302, 303, 307, 308) and "location" in page.headers:
                url = urljoin(url, page.headers["location"])
                continue
            if page.status in (404, 410):
                raise Reject("gone")
            if page.status != 200:
                # A refused PDF is never cached, so stopping the draw would stop every resume
                # too; like a B3 data file, a PDF that does not download fails qualification.
                raise Reject("PDF not downloadable", plain_status=page.status)
            self.rules.check(original)
            if not fresh:
                write_private(stamp, json.dumps({"fetched_at": fetched.isoformat()}).encode())
            self.saw(fetched)
            return output
        raise Reject("redirect loop")

    def post_player(
        self, url: str, data: bytes, headers: dict[str, str] | None = None, *, cache: bool = True
    ) -> Page:
        """A YouTube API reply, cached like the watch page so a resumed draw replays it.

        Call inside held(): a reply that pauses the draw (a bot check, a rate limit) must never
        be cached, or every resume would replay it. A recheck passes cache=False.
        """
        host = self.rules.check(url)
        entry = player_entry(url, data) if cache else None
        path = self.root / "player" / hashlib.sha256((entry or "").encode()).hexdigest()
        meta = path.with_suffix(".json")
        if entry is not None and meta.is_file():
            return self._cached(url, path, meta, None)
        fetched = self.clock()
        page = self._curl(url, host, 15_000_000, data, headers=headers)
        if entry is not None:
            self._store(path, meta, page, fetched)
        self.saw(fetched)
        return page

    def _curl(  # noqa: PLR0913 -- each request option is a separate curl argument
        self,
        url: str,
        host: str,
        limit: int | None,
        data: bytes | None = None,
        *,
        sink: Path | None = None,
        browser_ua: bool = False,
        headers: dict[str, str] | None = None,
        patience: Patience | None = None,
    ) -> Page:
        patience = patience or DEFAULT_PATIENCE
        port = urlsplit(url).port or (443 if url.startswith("https:") else 80)
        try:
            addresses = sorted({str(a[4][0]) for a in socket.getaddrinfo(host, port)})
        except OSError:
            if not resolves(DNS_PROBE):
                # 2026-12-13: a DNS outage journaled hundreds of instant rejections (PROTOCOL-3).
                raise PoolError("DNS unavailable; retry with the same seed") from None
            raise Reject("unresolved address") from None
        if not addresses or any(not ipaddress.ip_address(a).is_global for a in addresses):
            raise Reject("nonpublic address")
        interval = plain_interval(host, self.rules)
        time.sleep(max(0.0, self.last.get(host, 0) + interval - time.monotonic()))
        self.last[host] = time.monotonic()
        with TemporaryDirectory(dir=self.root) as td:
            head, body = Path(td) / "head", Path(td) / "body"
            ip = addresses[0]
            pin = f"{host}:{port}:[{ip}]" if ":" in ip else f"{host}:{port}:{ip}"
            proc = subprocess.run(  # noqa: S603
                [
                    shutil.which("curl") or "/usr/bin/curl",
                    "-q",
                    "--silent",
                    "--globoff",
                    "--noproxy",
                    "*",
                    "--proto",
                    "=http,https",
                    "--resolve",
                    pin,
                    "--max-time",
                    str(patience.max_transfer_s),
                    "--speed-limit",
                    str(MIN_SPEED_BPS),
                    "--speed-time",
                    str(patience.stall_s),
                    *(["--max-filesize", str(limit)] if limit is not None else []),
                    "--compressed",
                    # A caller's own User-Agent header names the client instead.
                    *(
                        []
                        if any(k.lower() == "user-agent" for k in headers or {})
                        else ["-A", BROWSER_UA if browser_ua else "CapabilityBenchmark/1.0"]
                    ),
                    "-D",
                    str(head),
                    "-o",
                    str(body),
                    "-w",
                    "%{http_code}",
                    *(["--data-binary", "@-"] if data is not None else []),
                    *request_headers(data is not None, headers or {}),
                    "--",
                    url,
                ],
                capture_output=True,
                input=data,
                timeout=patience.max_transfer_s + 10,
                check=False,
            )
            if proc.returncode == 63:
                raise Reject("file too large")
            if (
                proc.returncode in _NO_ANSWER
                and not reachable(ip, port)
                and reachable(*ONLINE_PROBE)
            ):
                # The host takes no connection while the internet answers: a dead site, not a
                # pause. yuka.dev stalled the overnight pilot this way (2026-12-11).
                raise Reject("host unreachable")
            if proc.returncode and self.online_failure_rejects and reachable(*ONLINE_PROBE):
                # One stalled data file held a whole draw part in pauses for 15 of 16 minutes
                # (2026-12-12): the rejection rule needs two pauses 10 minutes apart. A transfer
                # that fails while the internet answers says nothing about our network.
                raise Reject(f"transfer failed while online (curl exit {proc.returncode})")
            if proc.returncode:
                # Any curl failure, its timeout (exit 28) included.
                raise DownloadFailed("HTTP transfer failed; pause and retry with the same seed")
            status = int(proc.stdout)
            if status == 429:
                raise TooManyRequests("HTTP 429; pause before resuming the same draw")
            if status >= 500:
                raise DownloadFailed(f"HTTP {status}; pause and retry with the same seed")
            headers = {
                k.lower(): v.strip()
                for line in head.read_text("latin1").splitlines()
                if ":" in line
                for k, v in [line.split(":", 1)]
            }
            # The headers alone decide here, for every request. A page's body may mention a
            # rate limit for other reasons; only record pages, small API replies, read it
            # (pools.checked_page).
            if status == 403 and rate_limited(headers):
                raise QuotaError(PAGE_RATE_LIMIT)
            if sink is not None:
                if status == 200:
                    body.chmod(0o600)
                    body.replace(sink)
                return Page(url, status, headers, b"")
            return Page(url, status, headers, body.read_bytes())
