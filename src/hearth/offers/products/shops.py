"""The stores a product call reads, their search addresses and where their rows come from.

Measured 2026-11-26 with one search for "sony wh-1000xm6" through the public reader:
Walmart's rows come from its page state; Best Buy, Target, Newegg and B&H from result
cards; Bing Shopping from its organic grid, naming each merchant. Klarna answered with a
visitor check (HTTP 405), and Amazon, eBay, Google Shopping and camelcamelcamel refused an
earlier probe, so none of them is asked by the public reader. Amazon is read only through
the user's own browser, when the user set it up as a connected shop (products/owner.py).
"""

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from urllib.parse import quote_plus, urlsplit

from hearth.offers.products import bing, walmart
from hearth.offers.products.card_shops import bestbuy, bhphoto, cards_parser, newegg, target
from hearth.offers.products.contracts import Listing, ProductPage
from hearth.offers.products.store_state import BESTBUY_STATE, NEWEGG_STATE


@dataclass(frozen=True, slots=True)
class Shop:
    key: str
    name: str
    host: str
    search: str
    link: re.Pattern[str]
    parse: Callable[[ProductPage], tuple[Listing, ...]]
    state_ids: frozenset[str] = frozenset()
    # Page-data scripts without an id, kept by how their text starts (who sells each card).
    state_prefixes: tuple[str, ...] = ()
    # Product pages that read in time and can settle a variant the card leaves out.
    product_pages: bool = False
    # False for a store the public reader is never asked: Amazon answers it with 503.
    public: bool = True

    @property
    def origin(self) -> str:
        return f"https://{self.host}"

    def search_url(self, text: str, *, new_only: bool = False) -> str:
        facet = "&N=4814" if new_only and self.key == "newegg" else ""
        return f"https://{self.host}{self.search}{quote_plus(text)}{facet}"

    def matches(self, url: str) -> bool:
        parts = urlsplit(url)
        return parts.scheme == "https" and parts.hostname == self.host

    def product_url(self, url: str) -> bool:
        return self.matches(url) and bool(self.link.search(url))


_SHOPS = (
    Shop(
        "walmart",
        "Walmart",
        "www.walmart.com",
        "/search?q=",
        re.compile(r"/ip/(?:[^/?#]+/)?\d+"),
        walmart.parse,
        state_ids=frozenset(("__NEXT_DATA__",)),
        product_pages=True,
    ),
    Shop(
        "bestbuy",
        "Best Buy",
        "www.bestbuy.com",
        "/site/searchpage.jsp?st=",
        re.compile(r"/product/[^/?#]+/[A-Z0-9]{10}|/site/[^/?#]+/\d{7,8}\.p"),
        cards_parser(bestbuy),
        state_prefixes=(BESTBUY_STATE,),
    ),
    Shop(
        "target",
        "Target",
        "www.target.com",
        "/s?searchTerm=",
        re.compile(r"/p/[^?#]*/-/A-\d+"),
        cards_parser(target),
        product_pages=True,
    ),
    Shop(
        "newegg",
        "Newegg",
        "www.newegg.com",
        "/p/pl?d=",
        re.compile(r"/p/(?:N82E\d{11}|[A-Z0-9]{3}-[A-Z0-9]{4}-[A-Z0-9]{5})"),
        cards_parser(newegg),
        state_prefixes=(NEWEGG_STATE,),
        product_pages=True,
    ),
    Shop(
        "bhphoto",
        "B&H Photo",
        "www.bhphotovideo.com",
        "/c/search?q=",
        re.compile(r"/c/product/\d+-[A-Z]+"),
        cards_parser(bhphoto),
        product_pages=True,
    ),
    Shop(
        "bing",
        "Bing Shopping",
        "www.bing.com",
        "/shop?q=",
        re.compile(r"/shop/productdetails\?[^\"'#]*goid=\d+"),
        bing.parse,
    ),
    Shop(
        "amazon",
        "Amazon",
        "www.amazon.com",
        "/s?k=",
        re.compile(r"/dp/[A-Z0-9]{10}"),
        lambda page: (),
        public=False,
    ),
)
SHOPS: Mapping[str, Shop] = {shop.key: shop for shop in _SHOPS}
