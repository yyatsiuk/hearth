"""A product call's reads through the user's browser, inside the call's own caps.

A store's search page goes this way only after the public reader refused, was blocked or
timed out on it (Amazon is never asked publicly), and only for a store the user set up as
a connected shop (products/owner.py). The reads run one at a time, as the connected browser
allows, and count toward the call's read cap and deadline; the route's hourly allowance is
spent by the connected browser itself.
"""

import asyncio
import logging
import re
from collections.abc import Mapping

from hearth.models import Document
from hearth.offers.cars.contracts import Coverage, ReadTarget
from hearth.offers.cars.scheduler import _Queue
from hearth.offers.products.contracts import Listing, ProductPage
from hearth.offers.products.owner import FAILED, READ, OwnerShops, why_not
from hearth.offers.products.owner_rows import owner_rows
from hearth.offers.products.product_page import refine
from hearth.offers.products.shops import Shop

log = logging.getLogger(__name__)
# Opening a tab, rendering and capturing took 11 s for one store's search page (2026-11-20).
_ROOM_S = 12.0
_TIMED_OUT = re.compile(r"deadline|timed out", re.I)


def missed(public: Coverage | None) -> bool:
    """The public reader could not read this page: refused, blocked or timed out."""
    if public is None:
        return True
    timed_out = public.status == "error" and bool(_TIMED_OUT.search(public.reason))
    return public.status in {"refused", "paywall"} or timed_out


async def _one(
    queue: _Queue, owner: OwnerShops, shop: Shop, url: str, cap: int, *, page: bool = False
) -> Document | str:
    """One read through the user's browser, or why it was not made or gave nothing."""
    remaining = min(45.0, queue.deadline - asyncio.get_running_loop().time())
    if queue.total >= cap or remaining < _ROOM_S:
        return "the call's read budget was used"
    queue.total += 1
    try:
        async with asyncio.timeout(remaining):
            # The connected browser allows its own two seconds past the read's budget.
            return await owner.read(shop, url, remaining - 2.0, page=page)
    except TimeoutError:
        return "the read through the owner's browser timed out"
    except Exception as exc:
        # The optional bridge failing leaves the public result; never log request data.
        log.warning("Owner-browser read for %s failed (%s)", shop.key, type(exc).__name__)
        return "the read through the owner's browser failed"


def _coverage(
    shop: Shop, url: str, outcome: Document | str, found: int, public: Coverage | None
) -> Coverage:
    if isinstance(outcome, Document) and outcome.ok:
        return Coverage(
            source=shop.key,
            url=url,
            read_at=outcome.fetched_at,
            status="ok" if found else "empty",
            reason=f"{READ}{found} offers." if found else f"{READ}no offer cards on the page.",
        )
    why = why_not(outcome) if isinstance(outcome, Document) else outcome
    if public is not None:
        return public.model_copy(update={"reason": f"{public.reason}{FAILED}{why}."})
    return Coverage(
        source=shop.key,
        url=url,
        read_at=None,
        status="error",
        reason=f"Not asked by the public reader.{FAILED}{why}.",
    )


async def owner_searches(
    text: str,
    owner: OwnerShops,
    shops: Mapping[str, Shop],
    queue: _Queue,
    coverage: list[Coverage],
    cap: int,
) -> tuple[list[Listing], list[Coverage]]:
    """Each configured store the public reader missed, read once through the user's browser."""
    by_source = {c.source: c for c in coverage}
    rows: list[Listing] = []
    kept = list(coverage)
    for shop in shops.values():
        public = by_source.get(shop.key)
        if shop.public and not missed(public):
            continue
        if (url := owner.search_target(shop, shop.search_url(text))) is None:
            continue
        outcome = await _one(queue, owner, shop, url, cap)
        found = owner_rows(shop, outcome) if isinstance(outcome, Document) and outcome.ok else ()
        line = _coverage(shop, url, outcome, len(found), public)
        rows.extend(found)
        kept = [line if c is public else c for c in kept] if public else [*kept, line]
    return rows, kept


async def owner_pages(
    owner: OwnerShops,
    shops: Mapping[str, Shop],
    queue: _Queue,
    details: tuple[tuple[ReadTarget, Listing], ...],
    cap: int,
) -> tuple[dict[int, Listing], list[Coverage]]:
    """A product page through the user's browser for a row read that way, one a store."""
    refined: dict[int, Listing] = {}
    coverage: list[Coverage] = []
    for target, row in details:
        shop = shops[row.source]
        outcome = await _one(queue, owner, shop, target.url, cap, page=True)
        line = Coverage(
            source=shop.key,
            url=target.url,
            read_at=None,
            status="ok",
            reason="Product page read through the owner's browser.",
        )
        if isinstance(outcome, Document) and outcome.ok:
            refined[id(row)] = refine(row, ProductPage(**outcome.model_dump()))
        else:
            why = why_not(outcome) if isinstance(outcome, Document) else outcome
            line = line.model_copy(
                update={"status": "error", "reason": f"Product page not read: {why}."}
            )
        coverage.append(line)
    return refined, coverage
