"""Read the stores' search pages for a category's words and group the rows into products."""

import asyncio
from collections.abc import Mapping

from hearth.offers.cars.service import _Queue
from hearth.offers.cars.source_reads import Read
from hearth.offers.products.category import CategoryQuery, CategoryReport, group
from hearth.offers.products.owner import OwnerShops, hint
from hearth.offers.products.service import _CALL_DEADLINE_S, notes, search_stores
from hearth.offers.products.shops import SHOPS, Shop


async def research_category(
    q: CategoryQuery,
    read: Read,
    *,
    shops: Mapping[str, Shop] = SHOPS,
    owner: OwnerShops | None = None,
) -> CategoryReport:
    """One search page per store for the words (through the user's browser for a configured
    store the public reader missed); no product pages, no single answer."""
    queue = _Queue(deadline=asyncio.get_running_loop().time() + _CALL_DEADLINE_S)
    rows, coverage, searched = await search_stores(
        q.query, read, shops, queue, owner, new_only=q.market == "new"
    )
    every = tuple(coverage)
    report = group(q, tuple(rows), every, notes(None, searched, every))
    return report.model_copy(update={"owner_hint": hint(owner, shops, every)})
