"""Reader-facing explanations for document diagnostics that otherwise print as identifiers."""

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hearth.models import Document

INCOMPLETE = "incomplete: "
UNFILLED_VALUES = INCOMPLETE + "unfilled values"
ABSTRACT_PREVIEW = "abstract_access_required"

_NOTES = {
    UNFILLED_VALUES: (
        "Some displayed fields contain placeholders. Check the source data or open the page "
        "in a browser to verify those values."
    ),
    ABSTRACT_PREVIEW: "The abstract is shown. The full article requires access.",
    "distill_low_confidence": "Content selection kept less than a quarter of the visible text.",
    "document_link": "The page is short and offers the document itself by link.",
    "still_loading": "The page asked the reader to wait for its text; it was read too early.",
    "virtualized_content_limit": "Some items loaded during scrolling could not be retained.",
    "empty_search_app": "The page contains a search form. No results were available to read.",
    "board_list_not_read": "The board lists more jobs than the reader could identify.",
    "site_api_unavailable": "The site API could not supply the requested content.",
    "incomplete_comments": "Some comments in the thread were not available in the response.",
    "arxiv_pdf_only": "The paper's full text was read from its PDF.",
    "pdf_pages_without_text": "Some of the PDF pages read supplied no text.",
    "pdf_time_limit": "PDF parsing stopped at the time limit.",
    "pdf_unfinished": "The file was still downloading when the time ran out.",
    "pdf_reply_full": "The pages after these were not parsed: the reply was already full.",
    "no_transcript": "The video supplied no transcript.",
    "http_202_no_content": (
        "The server accepted the request (HTTP 202) and sent no content; it may be unfinished."
    ),
    "http_204_no_content": (
        "The server answered HTTP 204: the request succeeded and there is no content to read."
    ),
    "browser_http": "The browser's HTTP transport supplied this response.",
    "browser_http_failed": "The browser's HTTP transport failed to read the page.",
    "browser_http_unavailable": "The browser's HTTP transport was unavailable.",
    "browser_http_no_content": "The browser's HTTP transport returned no readable content.",
    "browser_recovery": "The recovery browser supplied this response.",
    "browser_recovery_failed": "The recovery browser could not read the page.",
    "browser_recovery_skipped_deadline": "Too little time remained for a second browser read.",
    "copy_not_awaited": "The other pages did not wait for an archived copy of this one.",
    "copy_skipped_deadline": "Too little time remained to look for a copy.",
    "fallback_policy": "Site policy withheld the paid fallback.",
    "fallback_skipped_deadline": "Too little time remained to use the paid fallback.",
    "connected_login_fallback": (
        "Your settings let your own Chrome read this page "
        "after the public reader met a sign-in page."
    ),
    "connected_login_fallback_unavailable": "No signed-in reading was available.",
    "connected_account_read_unavailable": "No account reading was available.",
    "connected_subscription_read": (
        "Your settings let your own Chrome read the subscription page."
    ),
    "connected_browser_preferred": (
        "Your Chrome read this page first because it recently answered a check on this site."
    ),
    "connected_check_fallback": (
        "Your settings let your own Chrome read this page when the public reader could not."
    ),
    "connected_check_fallback_unavailable": (
        "A reading from your own Chrome was unavailable for this page."
    ),
    "connected_check_fallback_met_check": (
        "Your own Chrome met a visitor check or a refusal on the live page."
    ),
    "connected_check_fallback_met_login": "Your own Chrome reached a sign-in page.",
    "connected_browser_uncached": "This reading from the connected browser was not cached.",
    "connected_browser_frames_omitted": "The connected browser omitted embedded frames.",
}
_COUNTS = {
    "connected_browser_fields_omitted": "Form fields omitted from the connected reading",
    "connected_browser_identity_omitted": "Identity details omitted from the connected reading",
    "own_place_withheld": "Location details chosen by the page and withheld from the reading",
}
_TOKEN = re.compile(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)+")
_HTTP = re.compile(r"http_([0-9]{3})_with_content")


def marked_incomplete(document: "Document") -> bool:
    return any(w.startswith(INCOMPLETE) for w in document.diagnostics.warnings)


def explanation(warning: str) -> str:
    if warning in _NOTES:
        return _NOTES[warning]
    if status := _HTTP.fullmatch(warning):
        return f"The server returned HTTP {status[1]} with readable page content."
    key, _, value = warning.partition(":")
    if key == "content_images" and value.isdecimal():
        images = "image holds" if value == "1" else "images hold"
        return f"{value} {images} content that was not read as text. Inspect the pictures."
    if key in _COUNTS:
        return f"{_COUNTS[key]}: {value.strip()}."
    if key == "product_data_unused":
        return "Some declared product data was left out (" + value.replace("_", " ") + ")."
    # Some diagnostics already carry their explanation after the identifier. Older
    # caches and newer daemon versions can also supply codes this client has not seen.
    fallback = (value.strip() or key.replace("_", " ")).capitalize().rstrip(".") + "."
    return fallback if _TOKEN.fullmatch(key) else ""


def compact_warning(warning: str) -> str:
    """A crawl index has no document metadata or room for the full warning notes."""
    note = explanation(warning)
    return f"{warning} ({note})" if note else warning
