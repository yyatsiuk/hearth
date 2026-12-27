"""Two honest routes for a page hearth could not read: an open copy of the same paper, and
an archived copy of the same URL. Both run only after the page itself failed, both name
what they read instead, and any failure of the route returns the original result.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from urllib.parse import parse_qsl, urlsplit

from hearth.config import RecoverySettings
from hearth.engine.adapters.errors import AdapterEndpointError
from hearth.engine.archive import wayback, works
from hearth.models import Document

log = logging.getLogger(__name__)

# Asks a JSON API and returns the body; raises when it does not answer 200.
Lookup = Callable[[str], Awaitable[bytes]]
# A lookup's answer about a page address: its capture, or None. ValueError when unreadable.
Parse = Callable[[bytes, str], wayback.Snapshot | None]
# Reads a URL through the normal ladder.
Read = Callable[[str], Awaitable[Document]]

# For each of the archive's two lookups. 3 of the index's 66 answers took longer (2026-12-25).
_LOOKUP_S = 5.0
# The same while the recovery browser still waits for a check, when the time costs nothing.
LOOKUP_BESIDE_S = 8.0
# The availability API alone: half its answers came within 0.14 s, one in ten took 5 s or more.
_HEAD_START_S = 1.0
# Transient refusals: the page itself is likely readable again soon.
_TRANSIENT = frozenset({"rate_limited", "http_429"})
# Query parameters that may carry a credential (signed S3 links, tokens, API keys). A URL
# with one is never sent to a third party: search results do hold signed S3 links.
_SECRET = re.compile(r"sig|token|key|secret|pass|auth|credential|session|x-amz-|x-goog-", re.I)
# Names that only resolve inside a private network (RFC 6762, RFC 8375, ICANN's .internal
# and common private-use names). Off that network they fail DNS like a dead site.
_PRIVATE_SUFFIXES = frozenset(
    {
        "local",
        "localhost",
        "internal",
        "intranet",
        "lan",
        "home",
        "corp",
        "private",
        "test",
        "example",
        "invalid",
        "onion",
        "arpa",
        "localdomain",
        "home.arpa",
    }
)


def secret_free(url: str) -> bool:
    """False when the URL carries user info or a parameter that may be a credential."""
    parts = urlsplit(url)
    if parts.username or parts.password:
        return False
    return not any(_SECRET.search(name) for name, _ in parse_qsl(parts.query))


def public_name(host: str) -> bool:
    """A host name that could belong to the public web; an address or a private name cannot."""
    labels = host.lower().rstrip(".").split(".")
    return (
        len(labels) >= 2
        and labels[-1].isalpha()
        and labels[-1] not in _PRIVATE_SUFFIXES
        and ".".join(labels[-2:]) not in _PRIVATE_SUFFIXES
    )


def gone_by_dns(document: Document) -> bool:
    return document.status == "error" and bool(document.block and document.block.kind == "dns")


def _blocked(document: Document) -> bool:
    kind = document.block.kind if document.block else ""
    return document.status == "blocked" and kind not in _TRANSIENT


def _failing(document: Document) -> bool:
    """The site's server answered with an error of its own, also when asked once more
    (engine/ladder/transient_retry.py)."""
    return (
        document.status == "error"
        and 500 <= (document.http_status or 0) < 600
        and document.block is not None
        and document.block.kind == "http_error"
    )


def only_a_copy_answers(document: Document) -> bool:
    """A block, or a failing server, that another request within the call does not lift."""
    return _blocked(document) or _failing(document)


def _gone(document: Document) -> bool:
    return document.status == "not_found" or gone_by_dns(document)


def original_state(document: Document) -> str:
    kind = document.block.kind if document.block else document.status
    if document.status == "blocked":
        return f"is blocked ({kind})"
    if document.status == "error":
        failing = f"cannot be read while its server is failing (HTTP {document.http_status})"
        return failing if _failing(document) else "is gone (the host name does not resolve)"
    if kind == "home_redirect":
        return "redirects to the site home page"
    if kind == "error_redirect":
        return "redirects to the site's error page"
    if kind.startswith("http_"):
        return f"is gone (HTTP {kind.removeprefix('http_')})"
    return "is gone (the site says the page was not found)"


def _usable(copy: Document) -> bool:
    # Block detection ran on the copy: a challenge, login or "not found" page is no copy,
    # and an ok page with almost no text is likely a shell.
    return copy.ok and "thin_content" not in copy.diagnostics.warnings


def _label(original: Document, copy: Document, warning: str, meta: dict[str, str]) -> Document:
    return copy.model_copy(
        update={
            "url": original.url,
            "meta": {**copy.meta, "original_state": original_state(original), **meta},
            "diagnostics": copy.diagnostics.model_copy(
                update={"warnings": (*copy.diagnostics.warnings, warning)}
            ),
        }
    )


async def open_copy(url: str, original: Document, lookup: Lookup, read: Read) -> Document | None:
    work = works.identify(url)
    if work is None or not _blocked(original):
        return None
    try:
        locations = works.open_locations(
            await lookup(work.openalex_url), work, blocked_host=urlsplit(url).hostname or ""
        )
    except Exception as exc:
        log.info("OpenAlex lookup failed (%s)", type(exc).__name__)
        return None
    for location in locations:
        copy = await _read(read, location.url)
        if copy is None or not _usable(copy):
            continue
        meta = {"read_instead": copy.final_url or location.url, "identifier": work.label}
        if location.version:
            meta["copy_version"] = location.version
        return _label(original, copy, "open_copy", meta)
    return None


async def _read(read: Read, url: str) -> Document | None:
    try:
        return await read(url)
    except Exception as exc:
        log.info("Reading a copy failed (%s)", type(exc).__name__)
        return None


def _too_old(original: Document, captured: datetime, settings: RecoverySettings) -> bool:
    # A gone page has no newer version; one that is blocked or whose server fails has moved on.
    if _gone(original):
        return False
    return original.fetched_at - captured > timedelta(days=settings.archive_max_age_days)


async def _snapshot(
    url: str, lookup: Lookup, lookup_s: float = _LOOKUP_S
) -> wayback.Snapshot | None:
    """The archive's newest capture; its index is asked too when its API names none in a second.

    Of 22 pages the archive holds, asked three times each, the API said "no copy" 6 times, again
    when asked 2 and 5 s later, and refused once. The index named the copy every time (2026-12-25).
    """

    async def ask(name: str, question: str, parse: Parse) -> wayback.Snapshot | None:
        try:
            async with asyncio.timeout(lookup_s):
                return parse(await lookup(question), url)
        except Exception as exc:
            log.info("Wayback %s lookup failed (%s)", name, type(exc).__name__)
            return None

    api = ask("availability", wayback.availability_url(url), wayback.parse_availability)
    asked = [asyncio.create_task(api)]
    try:
        await asyncio.wait(asked, timeout=_HEAD_START_S)
        if asked[0].done() and (snapshot := asked[0].result()):
            return snapshot
        index = ask("index", wayback.index_url(url), wayback.parse_index)
        asked.append(asyncio.create_task(index))
        for answer in asyncio.as_completed(asked):
            if snapshot := await answer:
                return snapshot
        return None
    finally:
        for task in asked:
            task.cancel()
        await asyncio.gather(*asked, return_exceptions=True)


async def archived_copy(
    url: str,
    original: Document,
    lookup: Lookup,
    read: Read,
    settings: RecoverySettings,
    lookup_s: float = _LOOKUP_S,
) -> Document | None:
    if not (only_a_copy_answers(original) or _gone(original)):
        return None
    snapshot = await _snapshot(url, lookup, lookup_s)
    if snapshot is None or _too_old(original, snapshot.captured, settings):
        return None
    copy = await _read(read, snapshot.page_url)
    if copy is None or not _usable(copy):
        return None
    # The archive may redirect to the nearest capture; it must still be this page.
    landed = wayback.snapshot_of(copy.final_url)
    if (
        landed is None
        or not wayback.same_page(landed.original, url)
        or _too_old(original, landed.captured, settings)
    ):
        return None
    meta = {"read_instead": landed.public_url, "archived_at": landed.captured.date().isoformat()}
    unwrapped = copy.model_copy(
        update={
            "final_url": landed.public_url,
            "markdown": wayback.unwrap(copy.markdown),
            "links": tuple(dict.fromkeys(wayback.unwrap(link) for link in copy.links)),
            # The page's own canonical link, not the archive's rewrite of it.
            "meta": {key: wayback.unwrap(value) for key, value in copy.meta.items()},
        }
    )
    return _label(original, unwrapped, "archived_copy", meta)


def eligible(original: Document, settings: RecoverySettings) -> bool:
    return (
        settings.open_copy and _blocked(original) and works.identify(original.url) is not None
    ) or (settings.archive and (only_a_copy_answers(original) or _gone(original)))


# The routes were not started: too little of the read's own time was left for them.
SKIPPED = "copy_skipped_deadline"


def skipped(original: Document) -> Document:
    """The original result, saying that no copy was looked for."""
    diagnostics = original.diagnostics
    return original.model_copy(
        update={
            "diagnostics": diagnostics.model_copy(
                update={"warnings": (*diagnostics.warnings, SKIPPED)}
            )
        }
    )


def unanswered(endpoint: str, error: BaseException) -> bool:
    """Whether this failed lookup leaves open if there is a copy."""
    if endpoint.startswith(wayback.AVAILABILITY):
        return False  # the index is asked too, and what it says counts
    if endpoint.startswith(wayback.INDEX):
        return True
    return not isinstance(error, AdapterEndpointError)  # OpenAlex: 404 is an answer


async def recover(
    url: str,
    original: Document,
    lookup: Lookup,
    read: Read,
    settings: RecoverySettings,
    lookup_s: float = _LOOKUP_S,
) -> Document | None:
    """An open copy, else an archived copy, else None (the caller keeps the original)."""
    if settings.open_copy and (found := await open_copy(url, original, lookup, read)):
        return found
    if settings.archive:
        return await archived_copy(url, original, lookup, read, settings, lookup_s)
    return None
