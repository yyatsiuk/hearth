"""Reuse Hearth's anonymous reader and retain dated failures as evidence."""

import asyncio
import logging

from hearth.models import Document
from hearth.offers.cars.contracts import CarQuery, Coverage, Provider, Read, ReadTarget
from hearth.offers.cars.cost.maintenance import MAINTENANCE
from hearth.offers.cars.cost.prices import EIA, REPAIRPAL
from hearth.offers.cars.reader import PublicReader
from hearth.offers.cars.scheduler import host_key
from hearth.offers.cars.source_reads import SkippedRead, projection_query, wall_status
from hearth.ports import ScrapeEngine

log = logging.getLogger(__name__)
# Reads stop here, and the reply is built from what finished by REPLY_S: both stay inside
# the client's 130 s deadline (daemon/batch_protocol.BATCH_REPLY_TIMEOUT_S).
READS_S = 100
REPLY_S = 115
# A second read of one publisher waits, as a car call does (cars/scheduler._SPACING_S).
_SPACING_S = 3.0


def finished[T](task: asyncio.Task[T], fallback: T, notes: list[str], name: str) -> T:
    """A finished part's result; an unfinished one is stopped and named in the notes."""
    if task.done():
        return task.result()
    task.cancel()
    # Let a stopped read unwind in the background; the reply does not wait for its teardown.
    task.add_done_callback(lambda done: None if done.cancelled() else done.exception())
    notes.append(f"{name} did not finish before the call deadline.")
    return fallback


def bind_cost_reader(
    engine: ScrapeEngine, query: CarQuery, *, families: tuple[Provider, ...]
) -> Read:
    """Use the joined public reader and register the supplemental cost sources."""
    return PublicReader(engine, query, families=(*families, EIA, REPAIRPAL, MAINTENANCE))


class ReadSet:
    """Share successful and failed reads within one call, pacing each publisher."""

    def __init__(self, read: Read, *, deadline: float | None = None) -> None:
        self._read = read
        self._docs: dict[tuple[str, str, CarQuery | None], Document] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._started: dict[str, float] = {}
        self._stopped: set[str] = set()
        self._overall = asyncio.Semaphore(2)
        self._deadline = asyncio.get_running_loop().time() + 110 if deadline is None else deadline

    async def __call__(self, target: ReadTarget) -> Document:
        host = host_key(target.url)
        query = projection_query.get() if target.role == "inventory" else None
        key = (target.source, target.url, query)
        async with self._locks.setdefault(host, asyncio.Lock()):
            if key in self._docs:
                return self._docs[key]
            if host in self._stopped:
                raise SkippedRead("Publisher already refused an original read.")
            loop = asyncio.get_running_loop()
            if host in self._started:
                await asyncio.sleep(
                    max(0, min(self._deadline, self._started[host] + _SPACING_S) - loop.time())
                )
            async with self._overall, asyncio.timeout_at(min(self._deadline, loop.time() + 55)):
                if loop.time() >= self._deadline:
                    raise TimeoutError
                self._started[host] = loop.time()
                doc = await self._read(target)
            self._docs[key] = doc
            if wall_status(doc):
                self._stopped.add(host)
            return doc


async def fetch(read: Read, target: ReadTarget) -> Document | Coverage:
    try:
        doc = await read(target)
    except SkippedRead:
        return failure(target, "skipped", "Publisher already refused an original read.")
    except TimeoutError:
        return failure(target, "error", "Public read timed out.")
    except (OSError, ValueError, RuntimeError) as exc:
        log.warning("Cost source %s failed (%s)", target.source, type(exc).__name__)
        return failure(target, "error", "Public read failed.")
    return _check(target, doc)


def _check(target: ReadTarget, doc: Document) -> Document | Coverage:
    if wall := wall_status(doc):
        code = f" (HTTP {doc.http_status})" if doc.http_status else ""
        return failure(target, wall, f"Public source refused{code}.", doc)
    if not doc.ok or (doc.http_status is not None and doc.http_status >= 400):
        status = doc.status if doc.status in {"not_found", "unsupported"} else "error"
        code = f" (HTTP {doc.http_status})" if doc.http_status is not None else ""
        return failure(target, status, f"Public page unavailable{code}.", doc)
    if doc.final_url != target.url or doc.url != target.url:
        return failure(target, "error", "Public read changed the selected address.", doc)
    return doc


def failure(target: ReadTarget, status: str, reason: str, doc: Document | None = None) -> Coverage:
    return Coverage.model_validate(
        {
            "source": target.source,
            "url": target.url,
            "read_at": doc.fetched_at if doc else None,
            "status": status,
            "reason": reason,
        }
    )
