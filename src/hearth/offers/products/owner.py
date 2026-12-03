"""A store's own search page through the user's browser, when the user opted the store in.

The user lists the shops agents may read automatically through their own Chrome in
`[[connected_shops]]`, each with an hourly allowance, and that alone opens product pages
only. A search runs in the user's account and lands in its history, so a product call reads
a store's search page this way only when the user also lists the shop in
`[connected_offers_search]` (docs/CONNECTED_BROWSER.md, "Set up a shop"). Then, when the
store's search page is refused, blocked or times out on the public reader, the call reads
that same search address once through the connected route, which keeps every rule of its
own: the grant, the protected sites, the identity withholding, the hourly allowance, no
clicks and no forms. Amazon, which answers the public reader with 503, is read only this
way. Any other store is left to the public reader, with a hint when it refused.

One object serves one call: it counts the call's reads through the user's browser, at most
one search page and one product page a store.
"""

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from typing import Protocol
from urllib.parse import urlsplit

from hearth.config import Settings
from hearth.config.connected_browser.catalog import product_target, search_target, shop_layout
from hearth.connected_browser import quota
from hearth.connected_browser.service import After
from hearth.connected_browser.status import ALLOW, CONNECT
from hearth.engine.detect.checks import PASSABLE_KINDS
from hearth.models import Document, ScrapeOptions
from hearth.offers.cars.contracts import Coverage
from hearth.offers.products.shops import Shop

THROUGH = "through the owner's browser"
# A coverage reason: a search page read through the user's browser, or why it was not.
READ = "Through the owner's browser: "
FAILED = " Owner's browser: "
DOC = 'docs/CONNECTED_BROWSER.md, "Set up a shop"'
_WHY = {
    quota.CEILING: "its hourly allowance of reads through the owner's browser is used up",
    quota.TOTAL_CEILING: "the owner's browser's shared hourly allowance is used up",
    quota.UNAVAILABLE: "the owner's browser allowance could not be checked",
    CONNECT: "the owner's browser is not connected",
}


class OwnerBrowser(Protocol):
    """What a product call uses of the daemon's connected browser."""

    async def scrape(
        self,
        url: str,
        options: ScrapeOptions,
        *,
        automatic: bool = False,
        after: After = "login",
    ) -> Document: ...


def _layout(shop: Shop) -> str | None:
    return shop_layout(shop.origin)


@dataclass
class OwnerShops:
    browser: OwnerBrowser
    # `[[connected_shops]]` origins, and those also opted in for product-call searches.
    origins: frozenset[str]
    searches: frozenset[str] = frozenset()
    searched: set[str] = field(default_factory=set)
    pages: set[str] = field(default_factory=set)

    def configured(self, shop: Shop) -> bool:
        """A store whose search a product call may run through the user's browser."""
        return shop.origin in self.origins and shop.origin in self.searches and readable(shop)

    def search_target(self, shop: Shop, url: str) -> str | None:
        """The catalog's own search address for this page, once a call for a configured store."""
        layout = _layout(shop)
        if not self.configured(shop) or shop.key in self.searched or layout is None:
            return None
        return search_target(shop.origin, layout, url)

    def page_target(self, shop: Shop, url: str) -> str | None:
        """The catalog's bare product link, once a call for a store read this way."""
        layout = _layout(shop)
        if shop.key not in self.searched or shop.key in self.pages or layout is None:
            return None
        return product_target(shop.origin, layout, shop.origin + urlsplit(url).path)

    async def read(self, shop: Shop, url: str, timeout_s: float, *, page: bool = False) -> Document:
        (self.pages if page else self.searched).add(shop.key)
        options = ScrapeOptions(timeout_s=max(1.0, min(timeout_s, 120.0)))
        return await self.browser.scrape(url, options, automatic=True, after="offers")


def readable(shop: Shop) -> bool:
    """The connected catalog has this store's search route (Walmart, Target, Amazon)."""
    layout = _layout(shop)
    probe = shop.search_url("x")
    return layout is not None and search_target(shop.origin, layout, probe) is not None


def owner_shops(browser: OwnerBrowser | None, settings: Settings, source: str) -> OwnerShops | None:
    """The call's route through the user's browser, or None: no configured shop, no
    connected browser, or an MCP call where the user has not allowed MCP reads."""
    if browser is None or not settings.connected_shops:
        return None
    if source == "mcp" and not settings.connected_mcp:
        return None
    origins = frozenset(entry.origin for entry in settings.connected_shops)
    searches = frozenset(settings.connected_offers_search.origins)
    return OwnerShops(browser=browser, origins=origins, searches=searches)


def why_not(doc: Document) -> str:
    """Why a read through the user's browser gave no rows, in a few words."""
    if doc.error in _WHY:
        return _WHY[doc.error]
    if doc.error and doc.error.endswith(ALLOW):
        return "the owner's browser has not been granted this shop"
    if doc.status == "blocked" and doc.block is not None and not doc.error:
        met = "a check" if doc.block.kind in PASSABLE_KINDS else "a refusal"
        return f"the owner's browser met {met} too"
    if doc.status == "login_wall":
        return "the owner's browser met a sign-in page"
    return "the read through the owner's browser failed"


def hint(
    owner: OwnerShops | None, shops: Mapping[str, Shop], coverage: Collection[Coverage]
) -> tuple[str, ...]:
    """Stores the user's browser could read once set up for product-call searches: a store
    the public reader refused, and Amazon when it is a configured shop without the opt-in."""
    if owner is None:
        return ()
    refused = {c.source for c in coverage if c.status in {"refused", "paywall"}}
    return tuple(
        shop.name
        for key, shop in shops.items()
        if readable(shop)
        and not owner.configured(shop)
        and (key in refused if shop.public else shop.origin in owner.origins)
    )
