"""One host's certain refusal ends its siblings (docs/DESIGN.md section 5, Failing fast).

A tester's `batch-scrape` of two Broadway Direct pages took 58 s and one of two StubHub pages
38 s (2026-11-26): each address of a refusing host paid its own wait, the second queued
behind the first for the user's browser. Within one batch or one `evidence` call, once a
read of a host ends in a certain refusal by a check (refusal_exit.CERTAIN_KINDS less the
rate limits), or both readers met its check, pending reads of that host wake and answer
with that refusal and its age. A different host is never affected, and
`fresh` still asks.
"""

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from urllib.parse import urlsplit

from hearth.engine.detect.checks import unlock_command
from hearth.engine.ladder.refusal_exit import CERTAIN_KINDS
from hearth.models import Diagnostics, Document, ScrapeOptions

# Marks an answer taken from another address's refusal (document_output.py).
SIBLING = "host_refused"
# A check refuses the host. A rate limit is left out: the host pause (host_pause.py) already
# scopes it, to an address when its Retry-After names one (a 503 for maintenance).
KINDS = CERTAIN_KINDS - {"rate_limited", "http_429"}


@dataclass(frozen=True, slots=True)
class _Refusal:
    document: Document
    when: float


class HostRefusals:
    """The certain refusals of one call, by host."""

    def __init__(self) -> None:
        self._hosts: dict[str, _Refusal] = {}
        self._waiting: dict[str, dict[asyncio.Timeout, str]] = {}

    def record(self, document: Document) -> None:
        """Keep the first certain refusal of a host; anything else is not a host's refusal."""
        block = document.block
        if (
            document.cached
            or document.meta.get(SIBLING)
            or document.status != "blocked"
            or block is None
            or block.kind not in KINDS
        ):
            return
        host = _host(document.url)
        if host in self._hosts:
            return
        self._hosts[host] = _Refusal(document, time.monotonic())
        for limit, url in self._waiting.get(host, {}).items():
            if url != document.url:
                limit.reschedule(0)

    @asynccontextmanager
    async def watching(self, url: str, options: ScrapeOptions) -> AsyncIterator[None]:
        """Wake a pending read at the refusal, even inside a host or browser queue."""
        if answer := self.answer(url, options):
            raise SiblingRefused(answer)
        host = _host(url)
        waiting = self._waiting.setdefault(host, {})
        limit = asyncio.timeout(None)
        try:
            async with limit:
                waiting[limit] = url
                yield
        except TimeoutError:
            if limit.expired() and (answer := self.answer(url, options)):
                raise SiblingRefused(answer) from None
            raise
        finally:
            del waiting[limit]
            if not waiting:
                del self._waiting[host]

    def answer(self, url: str, options: ScrapeOptions) -> Document | None:
        """Another address's refusal of this host, for `url`; None to read `url` itself."""
        refusal = self._hosts.get(_host(url))
        if options.fresh or refusal is None or refusal.document.url == url:
            return None
        original = refusal.document
        assert original.block is not None
        seconds = int(time.monotonic() - refusal.when)
        age = "a moment ago" if seconds < 5 else f"{seconds} s ago"
        evidence = (
            f"The same host refused {original.url} {age} in this call: {original.block.evidence}"
        )
        # A pass is the host's, but the step names this address (checks.with_unlock_hint).
        step = original.block.suggestion.replace(unlock_command(original.url), unlock_command(url))
        return original.model_copy(
            update={
                "url": url,
                "final_url": url,
                "cached": True,
                "markdown": "",
                "block": original.block.model_copy(
                    update={"evidence": evidence, "suggestion": step}
                ),
                "meta": {SIBLING: original.url},
                "diagnostics": Diagnostics(attempts=0),
            }
        )


class SiblingRefused(Exception):
    def __init__(self, answer: Document) -> None:
        self.answer = answer


host_refusals: ContextVar[HostRefusals | None] = ContextVar("hearth_host_refusals", default=None)


def watching(url: str, options: ScrapeOptions) -> AbstractAsyncContextManager[None]:
    scope = host_refusals.get()
    return scope.watching(url, options) if scope and not options.fresh else nullcontext()


def sibling_answer(url: str, options: ScrapeOptions) -> Document | None:
    """The call's answer for `url` from a sibling's refusal, when there is one."""
    scope = host_refusals.get()
    return scope.answer(url, options) if scope is not None else None


def record_refusal(document: Document) -> None:
    if (scope := host_refusals.get()) is not None:
        scope.record(document)


def _host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").rstrip(".")
    except ValueError:
        return ""
