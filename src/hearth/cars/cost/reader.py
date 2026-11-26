"""Reuse Hearth's anonymous reader and retain dated failures as evidence."""

import asyncio
import logging

from hearth.cars.contracts import CarQuery, Coverage, Provider, ReadTarget
from hearth.cars.cost.maintenance import MAINTENANCE
from hearth.cars.cost.prices import EIA, REPAIRPAL
from hearth.cars.reader import PublicReader, read_public
from hearth.cars.service import Read, SkippedRead, host_key, wall_status
from hearth.models import Document
from hearth.ports import ScrapeEngine

log = logging.getLogger(__name__)


class InventoryTarget(ReadTarget):
    query: CarQuery


def bind_cost_reader(
    engine: ScrapeEngine, query: CarQuery, *, families: tuple[Provider, ...]
) -> Read:
    """Bind inventory projection to the search selectors for each compared vehicle."""
    bound = (*families, EIA, REPAIRPAL, MAINTENANCE)
    read = PublicReader(engine, query, families=bound)
    providers = {provider.key: provider for provider in bound}

    async def dispatch(target: ReadTarget) -> Document:
        if isinstance(target, InventoryTarget):
            return await read_public(
                engine, target, providers[target.source], inventory=target.query
            )
        return await read(target)

    return dispatch


class ReadSet:
    """Share successful and failed reads within one call, pacing each publisher."""

    def __init__(self, read: Read) -> None:
        self._read = read
        self._docs: dict[tuple[str, str, CarQuery | None], Document] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._started: dict[str, float] = {}
        self._stopped: set[str] = set()
        self._overall = asyncio.Semaphore(2)
        self._deadline = asyncio.get_running_loop().time() + 110

    async def __call__(self, target: ReadTarget) -> Document:
        host = host_key(target.url)
        query = target.query if isinstance(target, InventoryTarget) else None
        key = (target.source, target.url, query)
        async with self._locks.setdefault(host, asyncio.Lock()):
            if key in self._docs:
                return self._docs[key]
            if host in self._stopped:
                raise SkippedRead("Publisher already refused an original read.")
            loop = asyncio.get_running_loop()
            if host in self._started:
                await asyncio.sleep(
                    max(0, min(self._deadline, self._started[host] + 3) - loop.time())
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
