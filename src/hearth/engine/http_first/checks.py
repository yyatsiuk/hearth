"""Whether a plain response, and what was extracted from it, may stand for the page."""

import re

from hearth.engine.direct import RawResource, public_rate_limit
from hearth.models import Document

# A meta refresh sends the browser elsewhere; the plain read would keep the interstitial.
_META_REFRESH = re.compile(rb"<meta[^>]+http-equiv\s*=\s*[\"']?refresh", re.I)
_HTML_TYPES = {"text/html", "application/xhtml+xml"}
# Fewer words than this and the read goes to the browser even on a trusted host: a shell
# that scripts fill in, or a page whose text is not in the markup.
MIN_WORDS = 50


def plain_verdict(raw: RawResource) -> str | None:
    """None when the response can be extracted; otherwise why it goes to the browser."""
    content_type = raw.headers.get("content-type", "").partition(";")[0].strip().lower()
    reasons = (
        (raw.status != 200, f"http_{raw.status}"),
        (public_rate_limit(raw.status, raw.headers), "rate_limited"),
        (raw.headers.get("cf-mitigated", "").lower() == "challenge", "challenge"),
        (content_type not in _HTML_TYPES, "not_html"),
        (not raw.body.strip(), "empty"),
        ("refresh" in raw.headers, "refresh"),
        ("attachment" in raw.headers.get("content-disposition", "").lower(), "attachment"),
        (_META_REFRESH.search(raw.body[:16384]) is not None, "meta_refresh"),
    )
    return next((reason for failed, reason in reasons if failed), None)


def document_verdict(document: Document) -> str | None:
    """None when the extraction looks like a page; otherwise why it goes to the browser."""
    if document.status != "ok":
        return document.block.kind if document.block else document.status
    if "thin_content" in document.diagnostics.warnings or document.stats.words < MIN_WORDS:
        return "thin"
    return None
