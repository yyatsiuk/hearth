"""Read the stores' search pages for a category's words and group the rows into products."""

import asyncio
from collections.abc import Mapping

from hearth.cars.service import _Queue
from hearth.cars.source_reads import Read
from hearth.products.category import CategoryQuery, CategoryReport, group
from hearth.products.service import _CALL_DEADLINE_S, notes, search_stores
from hearth.products.shops import SHOPS, Shop


async def research_category(
    q: CategoryQuery, read: Read, *, shops: Mapping[str, Shop] = SHOPS
) -> CategoryReport:
    """One search page per store for the words; no product pages, no single answer."""
    queue = _Queue(deadline=asyncio.get_running_loop().time() + _CALL_DEADLINE_S)
    rows, coverage, searched = await search_stores(q.query, read, shops, queue)
    return group(q, tuple(rows), tuple(coverage), notes(None, searched))
