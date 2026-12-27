"""Whether a plain response, and what was extracted from it, may stand for the page."""

import re

from hearth.engine.direct.client import RawResource
from hearth.engine.extract.hidden_text import WARNING as HIDDEN_TEXT
from hearth.engine.extract.page_completeness import EMPTY_RESULT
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


# The reading of an archive's stored copy over plain HTTP (engine/archive/reader.py).
COPY_SOURCE = "http_copy"
_PLAIN_SOURCES = frozenset(
    {
        "http",
        "http_first",
        "http_rescue",
        "http_stand_in",
        COPY_SOURCE,
        "served_html",
        "browser_response",
    }
)
# Why a plain reading that is an empty result beside a script goes to the browser.
EMPTY_SHELL = "scripted_empty"
# Why there is no plain reading when the response passed the client's size limit.
TOO_LARGE = "too_large"
# How the reasons begin that say no reading was made: no response came, or the rescue failed.
NO_RESPONSE = "no_response_"
RESCUE_FAILED = "rescue_"


class CopyUnreachable(ConnectionError):
    """The archive did not serve a copy it named; another request may be answered."""


_EMPTY_LINE = re.compile(EMPTY_RESULT, re.IGNORECASE)
_SCRIPT = re.compile(rb"<script\b([^>]*)>", re.IGNORECASE)
# Scripts that are data or templates: they draw nothing in, so a page with only these is static.
_DATA_SCRIPT = re.compile(
    rb"""\btype\s*=\s*["']?(?:application/(?:ld\+)?json|importmap|speculationrules"""
    rb"""|text/(?:template|html|x-template))""",
    re.IGNORECASE,
)


def unfilled_plain_read(document: Document) -> bool:
    return document.meta.get("html_source") in _PLAIN_SOURCES and unfilled_value(document.markdown)


def shell_plain_read(document: Document) -> bool:
    """A plain reading cached before the template check that the check now refuses."""
    return document.meta.get("html_source") in _PLAIN_SOURCES and shell_reading(document)


def unanswered(reason: str) -> bool:
    """Whether there was no plain reading to compare, whatever the host's pages are like.

    One busy minute timed out five comparisons with a large encyclopedia and one with a filings
    site; counted as disagreements they undid agreements of 0.98 and more (2026-12-21).
    """
    return reason == TOO_LARGE or reason.startswith((NO_RESPONSE, RESCUE_FAILED))


def shows_empty_result(markdown: str) -> bool:
    """A line that says only that there is nothing to show: what a page reads while loading.

    The wording is the settle sample's (`EMPTY_RESULT`), which holds a read open while the page's
    data request is in flight. A heading, list or emphasis marker does not change the line.
    """
    return any(_EMPTY_LINE.fullmatch(line.strip("#>*_+- \t")) for line in markdown.splitlines())


def scripted_empty(raw: RawResource, document: Document) -> bool:
    """A plain reading that is an empty result a script on the page may fill in.

    The response cannot say whether its script ever fills the result, and a render can: such a
    reading is never served, and it neither earns trust nor counts against it. A page without a
    script that draws (the empty result is all there is) is still a plain reading.
    """
    return shows_empty_result(document.markdown) and any(
        not _DATA_SCRIPT.search(attributes) for attributes in _SCRIPT.findall(raw.body)
    )


def empty_plain_read(document: Document) -> bool:
    """A plain empty result cached before the scripted-empty check; the script is not stored."""
    return document.meta.get("html_source") in _PLAIN_SOURCES and shows_empty_result(
        document.markdown
    )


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
