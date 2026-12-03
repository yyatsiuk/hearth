"""Values one product call passes between reading, identity and the reply."""

from decimal import Decimal
from typing import Literal

from hearth.models import Document, Frozen
from hearth.offers.cars.contracts import Coverage, Ref
from hearth.offers.products.query import ProductQuery

Condition = Literal["new", "refurbished", "open box", "used"]
SoldBy = Literal["store", "marketplace seller"]
Verdict = Literal["match", "other", "accessory", "bundle", "unconfirmed"]
Variant = tuple[tuple[str, str], ...]


class Card(Frozen):
    """One result card: its product link and the card's visible text pieces in order.

    `labels` holds the link's own names (aria-label, image alt, link text), which keep the
    full title where the visible text truncates it.
    """

    href: str
    texts: tuple[str, ...]
    labels: tuple[str, ...] = ()


class ProductPage(Document):
    """A read page plus what its snapshot held: result cards and embedded JSON."""

    cards: tuple[Card, ...] = ()
    state: tuple[str, ...] = ()
    target_store_item: str | None = None


class ProductIdentity(Frozen):
    """Product and variant facts shared by priced and unpriced cards."""

    title: str
    ids: tuple[tuple[str, str], ...] = ()
    colour: str | None = None
    condition: Condition | None = None
    condition_text: str | None = None


class Listing(ProductIdentity):
    """One offer as one page shows it, before identity is decided."""

    source: str
    store: str
    price: Decimal
    url: str
    ref: Ref
    via: str | None = None
    price_range: bool = False
    price_label: str | None = None
    regular: Decimal | None = None
    regular_label: str | None = None
    sale: bool = False
    sale_end: str | None = None
    stock: str | None = None
    # The marker for the store the page chose for its stock line, when it names one; never
    # the store itself (engine/extract/place/own.py).
    stock_where: str | None = None
    shipping: str | None = None
    membership: str | None = None
    sold_by: SoldBy | None = None
    item_id: str | None = None
    list_price: Decimal | None = None
    # Read through the user's own browser (a configured connected shop), not the public reader.
    owner: bool = False


class Offer(Frozen):
    listing: Listing
    verdict: Verdict
    reason: str
    variant: Variant = ()
    flags: tuple[str, ...] = ()
    also_via: tuple[str, ...] = ()
    # An aggregator's different price for this store row ("Bing Shopping lists $295.99").
    note: str | None = None
    unconfirmed_reason: str | None = None
    # Record fields the page did not state: condition, stock, shipping, sold_by.
    not_stated: tuple[str, ...] = ()

    @property
    def confirmed_on_store_page(self) -> bool:
        return self.listing.via is None and self.unconfirmed_reason is None


class VariantLine(Frozen):
    name: str
    offers: int
    lowest: Decimal
    store: str
    # False when the variant's lowest price was seen only through an aggregator.
    confirmed: bool = True


class Summary(Frozen):
    """Lowest and median come only from store pages read in this call."""

    stores: int
    store_pages: int
    lowest: Decimal | None
    lowest_store: str | None
    median: Decimal | None
    median_of: int
    # A lower price seen only through an aggregator, never the summary's lowest.
    unconfirmed: Decimal | None = None
    unconfirmed_store: str | None = None
    unconfirmed_via: str | None = None
    # Versions split the offers and the query named none: no single lowest, one per version.
    by_version: bool = False
    list_price: Decimal | None = None
    list_price_store: str | None = None


class SourceLine(Frozen):
    source: str
    read: int
    matched: int
    ranges: int = 0
    unstated_condition: int = 0
    unconfirmed_terms: int = 0
    owner: bool = False


class ProductReport(Frozen):
    query: ProductQuery
    offers_read: int
    products: int
    matched: int
    stores: int
    offers: tuple[Offer, ...]
    summary: Summary | None
    variants: tuple[VariantLine, ...]
    left_out: tuple[tuple[str, int], ...]
    sources: tuple[SourceLine, ...]
    coverage: tuple[Coverage, ...]
    notes: tuple[str, ...] = ()
    # Search pages asked for, and each store whose page gave nothing readable, with why.
    stores_asked: int = 0
    not_read: tuple[tuple[str, str], ...] = ()
    # The words typed into the stores' search, in order, and the stores asked a second time;
    # why a second wording that existed was not sent.
    searched: tuple[str, ...] = ()
    second_stores: int = 0
    second_skipped: str | None = None
    # Refused stores the user's browser could read once set up as connected shops.
    owner_hint: tuple[str, ...] = ()
