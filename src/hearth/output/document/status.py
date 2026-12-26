"""The status line, failure block, archive label and cache age of a reply."""

import re
from datetime import UTC, datetime

from hearth.answers.passages.counts import visible_text
from hearth.engine.archive.wayback import snapshot_of
from hearth.models import Document
from hearth.output.document.notes import _fresh
from hearth.output.document.own_chrome import own_chrome_line
from hearth.output.reply_text import _line
from hearth.output.untrusted_line import untrusted_line
from hearth.output.warning_text import (
    ABSTRACT_PREVIEW,
    explanation,
    marked_incomplete,
)
from hearth.policy.host_pause import RATE_LIMIT_STEP, reported_pause
from hearth.reading.continuation import full_requested, still_loading
from hearth.reading.steps import time_line
from hearth.reading.timing import render_step
from hearth.tools.caller import command, sizing, words

# Recoveries the read had no time left for, in the order the ladder tries them.
_NOT_TRIED = {
    "browser_recovery_skipped_deadline": "a second Chrome that does not announce automation",
    "copy_skipped_deadline": "an open or archived copy",
    "fallback_skipped_deadline": "the paid fallback",
}


def archive_label(doc: Document | None, listed_url: str = "") -> str:
    """Use the landed capture, including its clock time on older cached readings."""
    address = (doc.meta.get("read_instead") or doc.final_url) if doc else listed_url
    if capture := snapshot_of(address):
        return "archived copy of " + capture.captured.strftime("%Y-%m-%d %H:%M UTC")
    if doc and ("archived_copy" in doc.diagnostics.warnings or doc.meta.get("archived_at")):
        stamp = _line(doc.meta.get("archived_at", ""))
        return f"archived copy of {stamp}" if stamp else "archived copy (capture date unknown)"
    return ""


def cache_age(doc: Document) -> str:
    age = max(0, int((datetime.now(UTC) - doc.fetched_at).total_seconds()))
    if age >= 3600:
        return f"{age // 3600} h"
    if age >= 60:
        return f"{age // 60} min"
    return f"{age} s"


_STALE_FOR_CURRENT_S = 86_400
_LOADING = "The page had not finished loading."


_CURRENT = re.compile(r"\b(?:current(?:ly)?|latest|now|today|in effect)\b", re.I)


def _cached_line(doc: Document, query: str | None) -> str:
    held = doc.meta.get("open_page")
    line = f"Open page · read {cache_age(doc)} ago" if held else f"Cached · {cache_age(doc)} old"
    if marked_incomplete(doc):
        return f"{line}. This copy is incomplete. Use {_fresh()} to ask the site again."
    if held:
        return f"{line} and still held in memory. Use {_fresh()} to reload it."
    age = (datetime.now(UTC) - doc.fetched_at).total_seconds()
    if query and age >= _STALE_FOR_CURRENT_S and _CURRENT.search(query):
        # uscis.gov G-1055, 2026-11-26: a copy 43 hours old hid a row a fresh read showed.
        line += (
            "; the question asks for the current value and this copy is over a day old:"
            f" pass {'fresh=true (CLI: --fresh)' if sizing() else _fresh()} to read the page again"
        )
    return line


def _source(doc: Document) -> str:
    # HTTP first, a rescue of a browser read that ran out of time, or a plain reading that
    # stood in for an evidence call's render that was not back; or an archived copy.
    if doc.meta.get("html_source") in {"http_first", "http_rescue", "http_stand_in", "http_copy"}:
        return "plain HTTP"
    if doc.meta.get("html_source") == "browser_response":
        return "browser, page not rendered"
    credits = doc.meta.get("credits_used", "")
    if doc.tier == "fallback" and doc.meta.get("provider") == "firecrawl" and credits.isdecimal():
        return f"firecrawl (fallback, {credits} credits)"
    return doc.tier


def _status_routes(doc: Document) -> str:
    routes = dict.fromkeys((doc.diagnostics.egress, *doc.diagnostics.egress_routes))
    names = ", ".join(_line(route) for route in routes if route != "direct")
    return " · route: " + names if names else ""


def _failure(doc: Document, *, outline: bool = False) -> list[str]:
    block = reported_pause(doc, datetime.now(UTC)) or doc.block
    status = f"Status: {doc.status.upper()}"
    if block:
        status += f" ({_line(block.kind)})"
    if doc.http_status:
        # A response came back, so a reader ran; name it as a successful read does.
        status += f" · HTTP {doc.http_status} · via {_source(doc)}"
    fresh = _fresh(outline=outline)
    embedded = not outline and command() not in {"scrape", "outline"}
    if doc.cached and doc.meta.get("host_refused"):
        # Another address of this host was refused in the same call (sibling_refusals.py).
        status += f" (the same host refused another address {cache_age(doc)} ago)"
    elif doc.cached and doc.meta.get("recent_failure"):
        # A timeout or a reset is remembered for two minutes (engine/ladder/recent_failures.py).
        status += (
            f" (remembered, {cache_age(doc)} old; {fresh}"
            + (
                words(" or a longer timeout", " or a longer --timeout")
                if outline or command() == "scrape"
                else ""
            )
            + (")" if embedded else " asks the site again)")
        )
    elif doc.cached:
        # A block or a 404 is remembered for minutes (cache.py); the caller may not want that.
        age = max(0, int((datetime.now(UTC) - doc.fetched_at).total_seconds()))
        refresh = (
            ""
            if doc.meta.get("host_pause_until") or doc.status == "blocked"
            else f"; {fresh}"
            if embedded
            else f"; {fresh} asks the site again"
        )
        status += f" (remembered, {age // 60} min old{refresh})"
    steps = {
        "blocked": (
            "This site requires a human-operated browser. Do not retry with this tool; "
            "open the page in the user's own browser."
        ),
        "login_wall": "This content needs an account. Open it in the user's own browser.",
        "consent_wall": "A consent choice is required. Open it in the user's own browser.",
        "not_found": "Check the URL; the page was not found.",
        "unsupported": "Read the saved file directly, when available.",
        "error": "Check the URL and the network connection.",
    }
    evidence = block.evidence if block else doc.error
    result = [status + _status_routes(doc)]
    if evidence:
        result.append(f"Evidence: {untrusted_line(evidence, 600)}")
    # Some readers store the response header separately from their refusal message.
    if (
        block
        and block.kind in {"http_429", "rate_limited"}
        and (retry := doc.meta.get("retry_after"))
        and "retry-after:" not in block.evidence.lower()
        and not doc.meta.get("host_pause_until")
    ):
        result.append(f"Retry-After: {_line(retry)}")
    for warning in ("site_api_unavailable", "browser_recovery_failed"):
        if warning in doc.diagnostics.warnings:
            result.extend((f"Warnings: {warning}", explanation(warning)))
    # Each recovery runs inside the read's deadline; one that could not finish is not
    # started (docs/DESIGN.md section 5, One budget).
    if skipped := [name for key, name in _NOT_TRIED.items() if key in doc.diagnostics.warnings]:
        result.append(f"Not tried in the time left: {', '.join(skipped)}.")
    # A failure that took 10 s or more says which step took it (read_steps.py).
    if doc.diagnostics.total_ms >= 10_000:
        result.append(time_line(doc.meta, doc.diagnostics.total_ms))
    suggestion = block.suggestion if block else steps[doc.status]
    if block:
        if block.kind == "http_429":
            # A cached 429 can still carry the old generic human-check suggestion.
            suggestion = RATE_LIMIT_STEP
        # Cached failures retain the fetcher's original, caller-neutral receipt.
        suggestion = render_step(suggestion, outline=outline)
    result.append("Next step: " + _line(suggestion))
    result.extend(own_chrome_line(doc))
    if doc.saved_path:
        result.append(f"Saved: {_line(doc.saved_path)}")
    return result


# A query may return every word acquired from an incomplete source.
_PARTIAL_READ = frozenset(
    {
        ABSTRACT_PREVIEW,
        "possible_paywall",
        "pdf_partial",
        "pdf_time_limit",
        "pdf_unfinished",
        "pdf_pages_without_text",
        "incomplete_comments",
        "virtualized_content_limit",
        "connected_browser_incomplete",
        "connected_subscription_preview",
        "board_list_not_read",
        "no_transcript",
    }
)


def _matched_reason(markdown: str, query: str, limit: int, subject: str) -> str:
    # A posting's pay block can answer "salary" even when the block exceeds the budget.
    if len(markdown) > limit:
        return "No single passage stood out."
    # Raw HTML can hide text. Keep query punctuation literal (C# is different from C).
    if "<" not in markdown:
        words = query.lower().split()
        printed = {word.rstrip(".,;:!?") for word in visible_text(markdown).lower().split()}
        if words and printed.issuperset(words):
            where = "on" if subject == "page" else "in"
            return f"The query's words appear {where} the {subject}, which fits the passage budget."
    return f"No passage stood out, and the {subject} fits the passage budget."


def _whole_read_line(
    doc: Document, section: str | None, total: int, copy: str, why: str, query: str, limit: int
) -> str:
    target = "the whole section" if section else "the whole document"
    subject = "section" if section else "page"
    if doc.content_type == "office" and doc.markdown.startswith("## Sheet: "):
        if not section and "the rest of the sheet is not included." in doc.markdown:
            target = "the whole spreadsheet preview"
        if not why:
            why = "This format has no passages."
    elif marked_incomplete(doc) or _PARTIAL_READ.intersection(doc.diagnostics.warnings):
        target = "all the text read in this section" if section else "all the text read"
        subject = "text read"
    if still_loading(doc):
        target, subject, why = "all the text read so far", "text read so far", why or _LOADING
    if not why:
        why = (
            "The full view was requested."
            if full_requested()
            else _matched_reason(doc.markdown, query, limit, subject)
        )
    return f"Showing {target} ({total:,} words){copy}. {why}"
