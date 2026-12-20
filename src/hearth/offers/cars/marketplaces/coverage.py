"""Convert reader failures and page-level walls into sanitized coverage."""

import re
from typing import Literal

from hearth.engine.detect.verdict import standalone_verification
from hearth.models import Document
from hearth.offers.cars.contracts import Coverage, ReadTarget
from hearth.offers.cars.read_limits import limit_note

_OPEN = "Open this public page in your browser."
_REFUSAL = re.compile(
    r"(?:verification failed|access denied|request blocked|too many requests|"
    r"you(?:'ve| have) been blocked|(?:please )?verify (?:that )?you are (?:a )?human|"
    r"sign in to continue|log in to continue|"
    r"just a moment|security check required|captcha verification|"
    r"accept cookies to continue|enable javascript and cookies to continue)",
    re.I,
)
_PAYWALL = re.compile(r"(?:subscribe|subscription required|subscribe to (?:continue|read))", re.I)

type FailureStatus = Literal["refused", "paywall", "not_found", "error", "unsupported"]
_FAILURES: dict[FailureStatus, str] = {
    "refused": "Public page refused this read.",
    "paywall": "Public page requires payment or a subscription.",
    "not_found": "Public page was not found on this read.",
    "unsupported": "Reader returned an unsupported document.",
    "error": "Reader could not retrieve this public page.",
}
_HTTP_FAILURE: dict[int, FailureStatus] = {
    401: "refused",
    402: "paywall",
    403: "refused",
    404: "not_found",
    406: "refused",
    410: "not_found",
    451: "refused",
    999: "refused",
}
_DOCUMENT_FAILURE: dict[str, FailureStatus] = {
    "blocked": "refused",
    "login_wall": "refused",
    "consent_wall": "refused",
    "not_found": "not_found",
    "unsupported": "unsupported",
    "error": "error",
}


class InventoryCoverage(Coverage):
    """Per-read counts before VIN grouping. The public receipt also describes them in words."""

    cards_read: int
    search_from_zip: int = 0
    delivery_to_zip: int = 0
    delivery_zip_unconfirmed: int = 0
    in_bounds: int
    unchecked: int


def _failure_status(doc: Document) -> FailureStatus | None:
    http = doc.http_status or 0
    if failed := _HTTP_FAILURE.get(http) or _DOCUMENT_FAILURE.get(doc.status):
        return failed
    if http >= 400:
        return "error"
    if "possible_paywall" in doc.diagnostics.warnings:
        return "paywall"
    headings = (doc.title or "", *doc.markdown.splitlines()[:5])
    for candidate in headings:
        label = candidate.strip("#* .…")
        label = re.split(r"\s+(?:\||[-\u2013])\s+", label, maxsplit=1)[0]
        if _REFUSAL.fullmatch(label):
            return "refused"
        if _PAYWALL.fullmatch(label):
            return "paywall"
    return (
        "refused" if standalone_verification(doc.title or "", doc.markdown, rendered=True) else None
    )


def coverage(
    doc: Document,
    target: ReadTarget,
    *,
    status: Literal[
        "ok",
        "partial",
        "empty",
        "refused",
        "paywall",
        "not_found",
        "error",
        "unsupported",
        "skipped",
    ],
    reason: str,
    total: int | None = None,
    action: str | None = None,
) -> Coverage:
    read_at = doc.fetched_at if doc.fetched_at.utcoffset() is not None else None
    return Coverage(
        source=target.source,
        url=target.url,
        read_at=read_at,
        status=status,
        reason=reason,
        human_action=action or (_OPEN if status in {"refused", "paywall", "partial"} else None),
        source_total=total,
    )


def failure_coverage(doc: Document, target: ReadTarget) -> Coverage | None:
    if note := limit_note(doc):
        return coverage(doc, target, status=note.status, reason=note.reason, action=note.action)
    if status := _failure_status(doc):
        return coverage(doc, target, status=status, reason=_FAILURES[status])
    return None
