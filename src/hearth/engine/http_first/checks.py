"""Whether a plain response, and what was extracted from it, may stand for the page."""

import re

from hearth.engine.direct.client import RawResource
from hearth.engine.extract.hidden_text import WARNING as HIDDEN_TEXT
from hearth.engine.extract.value_slots import unfilled_value
from hearth.engine.http_first.shell import REASON as SHELL
from hearth.engine.http_first.shell import shell_reading
from hearth.models import Document
from hearth.output.warning_text import UNFILLED_VALUES

# A meta refresh sends the browser elsewhere; the plain read would keep the interstitial.
_META_REFRESH = re.compile(rb"<meta[^>]+http-equiv\s*=\s*[\"']?refresh", re.I)
_HTML_TYPES = {"text/html", "application/xhtml+xml"}
# Fewer words than this and the read goes to the browser even on a trusted host: a shell
# that scripts fill in, or a page whose text is not in the markup.
MIN_WORDS = 50


_PLAIN_SOURCES = frozenset({"http", "http_first", "http_rescue", "http_stand_in", "served_html"})


def unfilled_plain_read(document: Document) -> bool:
    return document.meta.get("html_source") in _PLAIN_SOURCES and unfilled_value(document.markdown)


def shell_plain_read(document: Document) -> bool:
    """A plain reading cached before the template check that the check now refuses."""
    return document.meta.get("html_source") in _PLAIN_SOURCES and shell_reading(document)


def plain_verdict(raw: RawResource) -> str | None:
    """None when the response can be extracted; otherwise why it goes to the browser."""
    content_type = raw.headers.get("content-type", "").partition(";")[0].strip().lower()
    # Only a 200 reaches the checks below, and a 200 is the page whatever rate headers it
    # carries (policy/throttle.py asks_to_wait); a 429, or a 403 or 503 that asks to wait, is
    # `http_N`.
    reasons = (
        (raw.status != 200, f"http_{raw.status}"),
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
    if HIDDEN_TEXT in document.diagnostics.warnings:
        # The response shows almost nothing; a browser may show the page its scripts build.
        return HIDDEN_TEXT
    if UNFILLED_VALUES in document.diagnostics.warnings or unfilled_value(document.markdown):
        return "unfilled_value"
    if shell_reading(document):
        return SHELL
    return None
