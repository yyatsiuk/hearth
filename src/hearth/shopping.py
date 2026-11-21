"""Shopping freshness and provenance shared by the cache and the agent's reply."""

import re
from urllib.parse import urlsplit

from hearth.connected_browser.catalog import public_product, public_shop
from hearth.models import Document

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
            or urlsplit(url).path.rstrip("/") in {"/s", "/search"}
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


def remote_shop_note(doc: Document) -> str:
    if doc.tier == "connected_browser":
        return ""
    if note := doc.meta.get("remote_shop_note"):
        return note
    if doc.tier == "fallback":
        reader = "Firecrawl's remote reader"
    elif (
        doc.meta.get("archived_at")
        or "archived_copy" in doc.diagnostics.warnings
        or urlsplit(doc.final_url).hostname == "web.archive.org"
    ):
        reader = "the archived copy"
    elif doc.meta.get("read_instead"):
        reader = "the alternate copy"
    elif any(
        route not in {"direct", "connected_browser"}
        for route in (doc.diagnostics.egress, *doc.diagnostics.egress_routes)
    ):
        reader = "the remote network route"
    else:
        return ""
    if not stock_bearing(doc):
        return ""
    note = f"Prices, stock, pickup and delivery below are for {reader}."
    # Quote only a self-contained location line, never numbers or names from unrelated prose.
    location = re.search(
        r"(?im)^[ \t>*-]*(?:\*\*Location\*\*[ \t]+([^\n]{1,200})"
        r"|((?:ship(?:s)? to|deliver(?:ing)? to|pickup at)[ \t]+[^\n]{1,120})"
        # Provider Markdown sometimes joins adjacent spans, e.g. "Ships toTest City, 00000".
        r"|((?-i:Ships to[A-Z])[^\n,]{0,60}, [0-9]{5}))[ \t]*$",
        doc.markdown,
    )
    return note + (
        " Page location: " + (location[1] or location[2] or location[3]).strip() if location else ""
    )


def mark_remote_shopping(doc: Document) -> Document:
    note = remote_shop_note(doc)
    if not note or doc.markdown.startswith(note + "\n\n"):
        return doc
    text = note + "\n\n" + doc.markdown
    return doc.model_copy(
        update={
            "markdown": text,
            "meta": {**doc.meta, "remote_shop_note": note},
            "stats": doc.stats.model_copy(
                update={"chars": len(text), "words": doc.stats.words + len(note.split())}
            ),
        }
    )
