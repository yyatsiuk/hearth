"""Bind product reads to Hearth's public reader and keep each page's cards and JSON."""

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import replace
from typing import cast

from hearth.engine.extract.place.own import withhold_own_place
from hearth.engine.router import ScrapeResult
from hearth.engine.snapshot.page import PageSnapshot
from hearth.engine.urls import clean_url
from hearth.models import Document, ScrapeOptions
from hearth.offers.cars.contracts import ReadTarget
from hearth.offers.cars.source_reads import wall_status
from hearth.offers.products.contracts import ProductPage
from hearth.offers.products.shops import SHOPS, Shop
from hearth.offers.products.snapshot_cards import cards, state
from hearth.offers.products.target_price import selected_id, store_holds
from hearth.ports import ScrapeEngine
from hearth.request_context import original_public, request_scope

# Fresh, never the paid fallback, and no retry that changes how the browser presents itself.
OPTIONS = ScrapeOptions(fresh=True, fallback=False, browser_recovery=False, browser_http=False)
Capture = Callable[[str, ScrapeOptions], Awaitable[ScrapeResult | None]]


def project(doc: Document, snapshot: PageSnapshot, shop: Shop, role: str) -> ProductPage:
    """A search page keeps its result cards and named state; a product page its JSON-LD.

    Cards come from the page after the reader's own store and ZIP are withheld, as the
    document was (engine/extract/place/own.py): a stock line never names the store the page chose.
    """
    search = role == "inventory"
    root, withheld = withhold_own_place(snapshot.root, snapshot.final_url)
    snapshot = replace(snapshot, root=root) if withheld else snapshot
    sku = selected_id(snapshot.final_url) if shop.key == "target" and not search else None
    selected_stock = (
        sku if sku and store_holds(state(snapshot, frozenset({"__NEXT_DATA__"})), sku) else None
    )
    return ProductPage(
        target_store_item=selected_stock,
        **doc.model_dump(),
        cards=cards(snapshot, shop.link) if search else (),
        state=(
            state(snapshot, shop.state_ids, shop.state_prefixes)
            if search
            else state(snapshot, frozenset())
        ),
    )


async def read_page(engine: ScrapeEngine, target: ReadTarget, shop: Shop) -> Document:
    if target.source != shop.key or not shop.matches(target.url):
        raise ValueError("Use a supported public store page")

    def redirect_allowed(url: str) -> bool:
        clean = clean_url(url)
        return bool(clean and shop.matches(clean))

    # The daemon facade and the direct Engine expose the same admitted snapshot (cars/reader).
    capture = getattr(engine, "inventory_artifact", None) or getattr(
        engine, "scrape_with_artifact", None
    )
    with request_scope("scrape"), original_public(redirect_allowed):
        result = await cast(Capture, capture)(target.url, OPTIONS) if capture else None
        if result is None:
            return await engine.scrape(target.url, OPTIONS)
    doc = result.document
    if result.snapshot is None or not doc.ok or wall_status(doc):
        return doc
    return await asyncio.to_thread(project, doc, result.snapshot, shop, target.role)


class ProductReader:
    """The `Read` a product call uses: one store page through the engine it was given."""

    def __init__(self, engine: ScrapeEngine, shops: Mapping[str, Shop] = SHOPS) -> None:
        self._engine = engine
        self._shops = shops

    async def __call__(self, target: ReadTarget) -> Document:
        return await read_page(self._engine, target, self._shops[target.source])
