"""Record attempted network access, with a closed offline transport boundary."""

import asyncio
import sys
from collections import Counter
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import cache
from time import monotonic
from urllib.parse import urlsplit

from panel import route_key

from hearth.models import Document
from hearth.offers.cars.contracts import ReadTarget

Read = Callable[[ReadTarget], Awaitable[Document]]


class _AuditState:
    active: list[str] | None = None


_state = _AuditState()
_DENIED_EVENTS = frozenset(
    {
        "socket.connect",
        "socket.sendto",
        "socket.sendmsg",
        "socket.getaddrinfo",
        "socket.gethostbyname",
        "socket.gethostbyaddr",
        "subprocess.Popen",
        "os.system",
        "os.posix_spawn",
    }
)
_REFUSALS = frozenset({401, 403, 405, 407, 429, 451})


def _audit(event: str, args: tuple[object, ...]) -> None:
    del args
    active = _state.active
    if active is not None and event in _DENIED_EVENTS:
        active.append(event)
        raise PermissionError("Offline replay attempted network or subprocess transport")


@cache
def _install_guard() -> None:
    sys.addaudithook(_audit)


@contextmanager
def no_transport() -> Iterator[list[str]]:
    _install_guard()
    if _state.active is not None:
        raise RuntimeError("Offline car replay is already active")
    attempts: list[str] = []
    _state.active = attempts
    try:
        yield attempts
    finally:
        _state.active = None


def refused(doc: Document) -> bool:
    text = f"{doc.title or ''}\n{doc.markdown[:400]}".casefold()
    return (
        doc.status in {"blocked", "login_wall", "consent_wall"}
        or doc.http_status in _REFUSALS
        or any(
            marker in text
            for marker in (
                "verification failed",
                "verify you are human",
                "captcha challenge",
                "checking your browser",
                "complete the security check",
                "just a moment",
                "access denied",
                "sign in to continue",
                "subscribe to continue",
            )
        )
    )


@dataclass(frozen=True, slots=True)
class Attempt:
    target: ReadTarget
    doc: Document | None
    reason: str | None = None


class SkippedRead(ValueError):
    """A scheduler called the reader for a target outside this eval budget."""


class LiveBudget:
    """Share a serial, capped allowlist across the entire selected live panel."""

    def __init__(self, reader: Read, allowed: dict[str, tuple[str, str]]) -> None:
        self.reader = reader
        self.allowed = allowed
        self.cache: dict[str, Document] = {}
        self.attempts: list[Attempt] = []
        self.violations: list[str] = []
        self._lock = asyncio.Lock()
        self._stopped: set[str] = set()
        self._count: Counter[str] = Counter()
        self._started: dict[str, float] = {}
        self._total = 0

    def _skip(self, target: ReadTarget, reason: str) -> None:
        self.attempts.append(Attempt(target, None, reason))
        raise SkippedRead(reason)

    async def __call__(self, target: ReadTarget) -> Document:
        async with self._lock:
            entry = self.allowed.get(route_key(target.url))
            if entry is None or entry[0] != target.source:
                self._skip(target, "Address outside the verified live panel allowlist")
            assert entry is not None
            _, group = entry  # Provider plus its publisher property, supplied by the ledger.
            if cached := self.cache.get(target.url):
                self.attempts.append(Attempt(target, cached, "reused identical read"))
                return cached
            if group in self._stopped or self._count[group] >= 2 or self._total >= 8:
                self._skip(target, "Live panel host refusal or budget reached")
            if group in self._started:
                await asyncio.sleep(max(0, self._started[group] + 3 - monotonic()))
            self._started[group] = monotonic()
            self._count[group] += 1
            self._total += 1
            doc = await self.reader(target)
            self._validate_read(target, doc)
            if refused(doc):
                self._stopped.add(group)
            self.cache[target.url] = doc
            self.attempts.append(Attempt(target, doc))
            return doc

    def _validate_read(self, target: ReadTarget, doc: Document) -> None:
        if (
            doc.url != target.url
            or doc.cached
            or doc.tier not in {"direct", "browser", "adapter"}
            or doc.diagnostics.attempts > 1
            or doc.diagnostics.egress != "direct"
            or urlsplit(doc.final_url).scheme != "https"
        ):
            self.violations.append("Live reader returned a non-original or retried read")
            raise ValueError(self.violations[-1])
