"""Cache lifetime metadata for publisher records and stock-bearing pages."""

import re
from urllib.parse import urlsplit

from hearth.config.connected_browser.catalog import public_listing, public_product, public_shop
from hearth.models import Document

# A record that changes within the day names how long a cached reading may answer for it.
RECORD_TTL = "record_ttl_s"

# Buy-box countdowns are stated in minutes. Pickup changed within twenty minutes in use.
STOCK_TTL_S = 60
_STOCK_TEXT = re.compile(
    r"\b(?:in stock|out of stock|pickup (?:as soon as|today|at)|free delivery|ships? to)\b"
    r"|[$€£]\s*\d",
    re.I,
)


def stock_bearing(doc: Document) -> bool:
    if not doc.ok or doc.content_type != "html":
        return False
    if doc.meta.get("product_source"):
        return True
    for url in (doc.url, doc.final_url):
        if (layout := public_shop(url)) and (
            public_product(url, layout)
            or public_listing(url, layout)
            or _STOCK_TEXT.search(doc.markdown)
        ):
            return True
    if re.search(r"(?:[$£€]\s*\d|\d[,.]\d{2}\s*[€£])", doc.markdown) and re.search(
        r"\b(?:pickup (?:as soon as|today|at)|free delivery|add to cart|out of stock)\b",
        doc.markdown,
        re.I,
    ):
        return True
    # An independently operated shop can publish commerce labels without structured data.
    return bool(
        re.search(r"(?im)^[-* ]*\*\*(?:price|availability|delivery|pickup)\*\*", doc.markdown)
        or (
            re.search(
                r"/(?:products?|collections?|shop|category|search)(?:/|$)",
                urlsplit(doc.url).path,
                re.I,
            )
            and _STOCK_TEXT.search(doc.markdown)
        )
    )
