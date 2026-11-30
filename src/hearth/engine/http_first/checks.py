"""Whether a plain response, and what was extracted from it, may stand for the page."""

import re

from hearth.engine.direct import RawResource, public_rate_limit
from hearth.engine.http_first.shell import REASON as SHELL
from hearth.engine.http_first.shell import shell_reading
from hearth.models import Document
from hearth.sections import fence_after_line

# A meta refresh sends the browser elsewhere; the plain read would keep the interstitial.
_META_REFRESH = re.compile(rb"<meta[^>]+http-equiv\s*=\s*[\"']?refresh", re.I)
_HTML_TYPES = {"text/html", "application/xhtml+xml"}
# Fewer words than this and the read goes to the browser even on a trusted host: a shell
# that scripts fill in, or a page whose text is not in the markup.
MIN_WORDS = 50


# A script can leave a value slot unfilled even when the surrounding prose is substantial.
_MARKER = re.compile(r"NaN|undefined|\{\{|\$\{")
_SLOT = r"(?:\b(?:NaN|undefined)\b|\{\{\s*(?:[\w.]+\s*)?\}\}|\$\{\s*\})"
_NUMERIC_LABEL = r"(?i:\b(?:price|rate|balance|amount|total|count|quantity|value|APY|APR)\b)"
_UNFILLED = re.compile(
    rf"[$£€¥]\s*{_SLOT}|{_SLOT}\s*(?:%|(?i:\b(?:APY|APR|USD|EUR|GBP)\b))"
    rf"|{_NUMERIC_LABEL}\s*:\s*{_SLOT}"
    r"|\{\{\s*\}\}|\$\{\s*\}"
)
_CODE = re.compile(r"(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)")
_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")


def unfilled_value(markdown: str) -> bool:
    if not _MARKER.search(markdown):
        return False
    fence = None
    columns: list[str] = []
    for line in markdown.splitlines():
        previous = fence
        fence = fence_after_line(fence, line)
        if previous is not None or fence is not None:
            continue
        row = line.startswith("|")
        if not row:
            columns = []
        if row and not columns:
            columns = re.split(r"(?<!\\)\|", line.strip("|"))
        if not _MARKER.search(line):
            continue
        # Link targets and code examples can contain placeholders without displaying a value.
        shown = _LINK.sub(r"\1", _CODE.sub(" ", line)).replace("*", "")
        # A standalone undefined paragraph can be all a scripted field has produced.
        if shown.strip() == "undefined" or _UNFILLED.search(shown):
            return True
        if row:
            cells = re.split(r"(?<!\\)\|", shown.strip("|"))
            # A rate column or a numeric row label supplies context; a glossary can define NaN.
            for header, cell in zip(columns, cells, strict=False):
                if re.fullmatch(_SLOT, cell.strip()) and (
                    re.search(_NUMERIC_LABEL, header)
                    or re.search(_NUMERIC_LABEL, cells[0])
                    or re.search(r"\b\d+\b", cells[0])
                ):
                    return True
    return False


_PLAIN_SOURCES = frozenset({"http", "http_first", "http_rescue", "http_stand_in", "served_html"})


def unfilled_plain_read(document: Document) -> bool:
    return document.meta.get("html_source") in _PLAIN_SOURCES and unfilled_value(document.markdown)


def shell_plain_read(document: Document) -> bool:
    """A plain reading cached before the template check that the check now refuses."""
    return document.meta.get("html_source") in _PLAIN_SOURCES and shell_reading(document)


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
    if unfilled_value(document.markdown):
        return "unfilled_value"
    if shell_reading(document):
        return SHELL
    return None
