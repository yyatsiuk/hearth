"""Document replies, including bounded passages and reply-local duplicate attribution."""

import json
import re
import secrets
import shlex
from collections import Counter
from datetime import UTC, datetime
from urllib.parse import urlsplit

from hearth.answers.passages.blocks import context_copies
from hearth.answers.passages.counts import visible_words
from hearth.answers.passages.excerpt import Excerpt, Selection
from hearth.answers.passages.history import History, remember
from hearth.answers.passages.more import selector_names
from hearth.answers.passages.select import selection
from hearth.engine.adapters.official_view import RecordView, record_view
from hearth.engine.adapters.release_fields import release_field_answer
from hearth.engine.recovery.wayback import snapshot_of
from hearth.models import Document
from hearth.output.page_downloads import downloads_line
from hearth.output.paging import _slice
from hearth.output.saved_body import html_at_pdf_address, writes_body
from hearth.output.sections import locate, render_outline, section_view, sections
from hearth.output.table_hints import next_row, row_hints
from hearth.output.untrusted_line import untrusted_line
from hearth.output.warning_text import (
    ABSTRACT_PREVIEW,
    UNFILLED_VALUES,
    explanation,
    marked_incomplete,
)
from hearth.policy.host_pause import RATE_LIMIT_STEP, reported_pause
from hearth.reading.continuation import full_requested, next_read
from hearth.reading.focus import PDF_SEARCH
from hearth.reading.steps import time_line
from hearth.reading.timing import render_step
from hearth.shopping import remote_shop_note
from hearth.structured.tree import exact_path
from hearth.temporal import document_dates, document_period, requested_period
from hearth.tools.caller import arg, command, scrape_step, sizing, words


def _line(value: str) -> str:
    return " ".join(value.split())


def _bounded(value: str, limit: int = 1200) -> str:
    suffix = "… (truncated)"
    if len(value) <= limit:
        return value
    return value[: limit - len(suffix)].rstrip() + suffix


def _delimiters(label: str, token: str | None = None) -> tuple[str, str]:
    token = token or secrets.token_hex(16)
    return (
        f"--- {label} (untrusted; token={token}) ---",
        f"--- end of {label} (token={token}) ---",
    )


# A bare token is easy to read past; these two change how the content should be used.
_WARNING_NOTES = {
    "product_price_missing": "This product page supplied no identifiable price for the item.",
    "product_price_mismatch": (
        "The displayed price and the declared offer differ. Both appear in the product facts."
    ),
    "connected_subscription_preview": (
        "The signed-in browser also sees only the preview. A subscription is needed."
    ),
    # The public reader's time ran out with the page's text on screen (still_loading.py).
    "incomplete: still loading when the time ran out": (
        "The page was still loading when its time ran out: this is what it showed by then, "
        "and content it had yet to show may be missing. {more_time}"
    ),
    # The extension took the page before its text settled or its data requests answered.
    "connected_browser_incomplete": (
        "The page was still loading when it was read: content it had yet to show may be missing."
    ),
    "possible_paywall": "Likely subscription preview. Treat the visible text as an excerpt.",
    # A closed posting must not pass for an open job (posting_facts.py).
    "posting_expired": 'Posting expired: the page says "{posting_expired}"',
    "thin_content": (
        "Thin content: only {words:,} words were found. The page may be empty, an error "
        "page, or need a login or interaction."
    ),
    # A long PDF is read a window of pages at a time; the rest needs another request.
    "pdf_partial": "Partial PDF: only pages {first:,}-{last:,} of {total:,} were {read}{why}",
    # Recognised text misreads characters a text layer never would; say which pages it is.
    "pdf_ocr": (
        "OCR text: {ocr_pages} read had no usable text layer, so their text was recognised "
        "from the page image on this machine and may misread characters, numbers and names. "
        "Their page comments are marked (OCR)."
    ),
    # A copy read instead of the page must never pass for a live read (docs/DESIGN.md 5).
    "archived_copy": (
        "Archived copy, not the live page: the page {original_state}, so this is the "
        "Internet Archive's capture of {archived_at}. It may be out of date."
    ),
    "open_copy": (
        "Open copy: the page {original_state}, so this is an open-access copy of the same "
        "work ({identifier}{version}). Its text may differ from the publisher's version."
    ),
    # The page as served, read because its scripts drew an error screen (served_html.py).
    "script_error_screen": (
        "Chrome showed an error screen once the page's scripts ran ({error_screen}). This is "
        "the page as the server sent it, read without running its scripts: content they draw "
        "may be missing."
    ),
    # A rescue is the page's markup, not what Chrome would have shown (docs/DESIGN.md 5).
    "browser_timeout": (
        "Chrome did not finish this page in time. This is its HTML read over plain HTTP, "
        "not rendered: content that scripts draw may be missing. {retry_browser}"
    ),
}
# Recoveries the read had no time left for, in the order the ladder tries them.
_NOT_TRIED = {
    "browser_recovery_skipped_deadline": "a second Chrome that does not announce automation",
    "copy_skipped_deadline": "an open or archived copy",
    "fallback_skipped_deadline": "the paid fallback",
}
_COPY_VERSIONS = {
    "submittedVersion": ", the submitted manuscript",
    "acceptedVersion": ", the accepted manuscript",
    "publishedVersion": ", the published version",
}


def _copy_fields(meta: dict[str, str]) -> dict[str, object]:
    return {
        "original_state": _line(meta.get("original_state", "could not be read")),
        "archived_at": _line(meta.get("archived_at", "an unknown date")),
        "identifier": _line(meta.get("identifier", "unknown identifier")),
        "version": _COPY_VERSIONS.get(meta.get("copy_version", ""), ""),
    }


def _ocr_pages(meta: dict[str, str]) -> str:
    count = meta.get("pdf_ocr_pages", "")
    if not count.isdecimal() or len(count) > 12:
        return "Some pages"
    return "1 page" if count == "1" else f"{int(count):,} pages"


def _fresh(*, outline: bool = False) -> str:
    if not outline and command() not in {"scrape", "outline"}:
        return scrape_step("fresh=true", "--fresh")
    return words("fresh=true", "--fresh")


def _note_fields(doc: Document, *, outline: bool) -> dict[str, object]:
    meta = doc.meta
    embedded = not outline and command() not in {"scrape", "outline"}
    fresh = _fresh(outline=outline)
    longer = (
        scrape_step("fresh=true, timeout_s=120", "--fresh --timeout 120")
        if embedded
        else words("fresh=true and timeout_s=120", "--fresh --timeout 120")
    )
    fields: dict[str, object] = {
        "words": doc.stats.words,
        "retry_browser": f"Retry Chrome with {fresh}."
        if embedded
        else f"Call again with {fresh} to try Chrome again.",
        "more_time": (
            f"Retry with {_fresh(outline=True)}."
            if outline
            else f"For a longer fresh read, use {longer}."
        ),
        "ocr_pages": _ocr_pages(meta),
        "error_screen": untrusted_line(meta.get("error_screen", "an error message"), 300),
        "posting_expired": untrusted_line(meta.get("posting_expired", "it has closed"), 300),
        # A read with a query searched every page it reached (engine/pdf/reader.py).
        "read": "searched for the query" if meta.get(PDF_SEARCH) == "true" else "read",
        **_copy_fields(meta),
    }
    if "pdf_partial" not in doc.diagnostics.warnings or not all(
        0 < len(meta.get(key, "")) <= 12 and meta[key].isdecimal()
        for key in ("pdf_pages", "pdf_first_page", "pdf_last_page")
    ):
        return fields | {"first": 0, "last": 0, "total": 0, "why": "."}
    first, last, total = (
        int(meta[key]) for key in ("pdf_first_page", "pdf_last_page", "pdf_pages")
    )
    if "pdf_time_limit" in doc.diagnostics.warnings:
        why = "; parsing timed out." if embedded else "; parsing stopped at the time limit."
        if meta.get("pdf_ocr_pages") == "0":
            why += " OCR returned text for 0 pages."
    elif last < total:
        count = last - first + 1
        why = (
            f"; {count:,} pages per read."
            if embedded
            else f"; hearth reads at most {count:,} pages per request."
        )
    else:
        why = (
            f" (from page {first})."
            if command() not in {"scrape", "outline"}
            else f" (from {arg('first_page', first)})."
        )
    if last < total:
        if invocation := next_read(first_page=last + 1):
            fields["next_pages"] = invocation
        else:
            step = (
                arg("first_page", last + 1)
                if outline or command() in {"scrape", "outline"}
                else scrape_step(f"first_page={last + 1}", f"--first-page {last + 1}")
            )
            why += f" Next: {step}." if embedded else f" Continue with {step}."
    return fields | {"first": first, "last": last, "total": total, "why": why}


def archive_label(doc: Document | None, listed_url: str = "") -> str:
    """Use the landed capture, including its clock time on older cached readings."""
    address = (doc.meta.get("read_instead") or doc.final_url) if doc else listed_url
    if capture := snapshot_of(address):
        return "archived copy of " + capture.captured.strftime("%Y-%m-%d %H:%M UTC")
    if doc and ("archived_copy" in doc.diagnostics.warnings or doc.meta.get("archived_at")):
        stamp = _line(doc.meta.get("archived_at", ""))
        return f"archived copy of {stamp}" if stamp else "archived copy (capture date unknown)"
    return ""


def _warning_notes(doc: Document, *, outline: bool = False) -> list[str]:
    notes = set(doc.diagnostics.warnings)
    if notes.intersection({"connected_subscription_preview", ABSTRACT_PREVIEW}):
        notes.discard("possible_paywall")
    fields = _note_fields(doc, outline=outline)
    lines = [note.format(**fields) for warning, note in _WARNING_NOTES.items() if warning in notes]
    for warning in dict.fromkeys(doc.diagnostics.warnings):
        if warning not in _WARNING_NOTES and (line := explanation(warning)):
            lines.append(_line(line))
    lines = [_bounded(line) for line in lines]
    if step := fields.get("next_pages"):
        lines.append(f"Next pages: {step}")
    return lines


def cache_age(doc: Document) -> str:
    age = max(0, int((datetime.now(UTC) - doc.fetched_at).total_seconds()))
    if age >= 3600:
        return f"{age // 3600} h"
    if age >= 60:
        return f"{age // 60} min"
    return f"{age} s"


_STALE_FOR_CURRENT_S = 86_400
_CURRENT = re.compile(r"\b(?:current(?:ly)?|latest|now|today|in effect)\b", re.I)


def _cached_line(doc: Document, query: str | None) -> str:
    line = f"Cached · {cache_age(doc)} old"
    if marked_incomplete(doc):
        return f"{line}. This copy is incomplete. Use {_fresh()} to ask the site again."
    age = (datetime.now(UTC) - doc.fetched_at).total_seconds()
    if query and age >= _STALE_FOR_CURRENT_S and _CURRENT.search(query):
        # uscis.gov G-1055, 2026-11-26: a copy 43 hours old hid a row a fresh read showed.
        line += (
            "; the question asks for the current value and this copy is over a day old:"
            f" pass {'fresh=true (CLI: --fresh)' if sizing() else _fresh()} to read the page again"
        )
    return line


def _read_instead(doc: Document) -> str | None:
    if doc.ok and (copy := doc.meta.get("read_instead")):
        return copy
    if doc.final_url == doc.url:
        return None
    try:
        requested, landed = (urlsplit(url).hostname for url in (doc.url, doc.final_url))
    except ValueError:
        # A failure can carry the malformed address that caused it.
        return None
    if requested and landed and landed.rstrip(".") != requested.rstrip("."):
        return doc.final_url
    return None


def _head(doc: Document, query: str | None = None, *, outline: bool = False) -> list[str]:
    lines = [_cached_line(doc, query)] if doc.ok and doc.cached else []
    lines.append(f"URL: {_line(doc.url)}")
    instead = _read_instead(doc)
    if html_at_pdf_address(doc):
        if not instead:
            lines.append(f"Final URL: {_line(doc.final_url)}")
        lines.append(
            "The .pdf address led to an HTML page. This reading contains that page's text."
        )
    if doc.title and record_view(doc) is None:
        # A quoted, single, capped line: the title is page text printed above the block.
        lines.append(
            "Title: " + json.dumps(_bounded(untrusted_line(doc.title), 320), ensure_ascii=False)
        )
    if instead:
        lines.append(f"Read instead: {_line(instead)}")
    elif doc.ok and doc.tier == "fallback":
        lines.append("Read instead: Firecrawl's remote reading of the page.")
    if note := remote_shop_note(doc):
        lines.append(_line(note))
    routes = tuple(
        route for route in doc.diagnostics.egress_routes if route != doc.diagnostics.egress
    )
    # The network exit, not the reader: "direct" is also a reader tier's name, and a failed
    # browser read showed only "Route: direct" (docs/DESIGN.md section 4, Egress routes).
    route = "Network route: " + _line(doc.diagnostics.egress)
    if routes:
        route += "; also " + ", ".join(_line(name) for name in routes)
    lines.append(route)
    if not doc.ok:
        lines.extend(_failure(doc, outline=outline))
        if doc.block and doc.block.kind == "not_rendered":
            # A heading can already be on screen while an empty content slot waits for data.
            lines.extend(w for w in doc.diagnostics.warnings if w.startswith("incomplete: "))
            lines.extend(
                explanation(w) for w in doc.diagnostics.warnings if w.startswith("content_images:")
            )
        return [*(_bounded(line) for line in lines), *_image_references(doc)]
    fetched = doc.fetched_at.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")
    # An adapter read is the site's own API; "adapter via adapter" told the reader nothing.
    kind = "site API" if doc.content_type == "adapter" else doc.content_type
    when = archive_label(doc) or f"fetched {fetched}"
    label = "INCOMPLETE" if UNFILLED_VALUES in doc.diagnostics.warnings else "ok"
    status = f"Status: {label} · {kind} via {_source(doc)} · {doc.stats.words:,} words · {when}"
    lines.append(status + _status_routes(doc))
    dates = document_dates(doc, header=not sizing())
    if dates:
        parts = [value.label for value in dates]
        if (
            query
            and (period := document_period(dates))
            and (request := requested_period(query))
            and (note := request.note(period))
        ):
            parts.append(note)
        lines.append(" · ".join(parts))
    if doc.meta.get("html_source") == "http_first":
        lines.append(_plain_note(doc, outline))
    lines = [_bounded(line) for line in lines]
    if doc.diagnostics.warnings:
        lines.append(_bounded("Warnings: " + ", ".join(_line(w) for w in doc.diagnostics.warnings)))
        lines.extend(_warning_notes(doc, outline=outline))
    if "archived_copy" in doc.diagnostics.warnings and (unlock := doc.meta.get("live_unlock")):
        lines.append(_bounded(f"To read the live page, ask the user to run `{_line(unlock)}`."))
    return [*lines, *_image_references(doc)]


def _image_references(doc: Document) -> list[str]:
    if not (refs := doc.meta.get("image_references")):
        return []
    opening, closing = _delimiters("image references")
    return [opening, refs, closing]


def render_header(doc: Document) -> str:
    """The document header alone: URL, title, route, status and warnings or the failure."""
    return "\n".join(_head(doc))


def render_outline_document(doc: Document, section: str | None = None) -> str:
    """Numbered headings with token sizes, so an agent reads only the section it needs."""
    lines = _head(doc, outline=True)
    if not doc.ok:
        return "\n".join(lines)
    try:
        outline = render_outline(doc, sections(doc.markdown), section)
    except ValueError as exc:
        outline = _bounded(f"Section: {_line(str(exc))}")
    record = record_view(doc)
    block = _record_content(outline, record) if record else _outline_block(outline)
    return "\n".join([*lines, "", *block])


def _record_content(content: str, record: RecordView | None) -> list[str]:
    if record is None:
        return [content]
    opening, closing = _delimiters("page content")
    return [opening, content, closing]


def _outline_block(content: str) -> list[str]:
    """An outline is the page's own headings; it never travels outside the untrusted markers."""
    opening, closing = _delimiters("page outline")
    return [opening, content, closing]


def render_document(
    doc: Document,
    max_chars: int = 30_000,
    offset: int | None = None,
    section: str | None = None,
    *,
    query: str | None = None,
    seen: History | None = None,
) -> str:
    validate_offset(query, offset)
    lines = _head(doc, query)
    if not doc.ok:
        return "\n".join(lines)
    saved_path = doc.saved_path
    record = record_view(doc)
    names = None
    if section is not None:
        try:
            outline, part = locate(doc.markdown, section)
            doc, where = section_view(doc, outline, part)
            if query is not None and not saved_path:
                absolute = selector_names(outline)
                names = {
                    s.number - part.number + 1: absolute[s.number]
                    for s in outline
                    if part.start <= s.start < part.end
                }
        except ValueError as exc:
            message = _bounded(f"Section: {_line(str(exc))}")
            return "\n".join([*lines, *_record_content(message, record)])
        lines.append(
            f"Section {part.number} of {len(outline)}"
            if record
            else _bounded(untrusted_line(where))
        )
    if saved_path:
        if summary := doc.meta.get("saved_summary"):
            # A data file's rows: how many, of how many sheets, and whether all (table_export).
            size = summary
        elif writes_body(doc, saved_path, section):
            kind = doc.content_type.upper()
            size = f"{len(doc.markdown.encode()):,} bytes, the {kind} body as received"
        else:
            # save_section wrote exactly this text, so its length is the size on disk.
            size = f"{len(doc.markdown):,} characters"
        return "\n".join([*lines, _bounded(f"Saved: {_line(saved_path)} ({size})")])
    embedded_xml = (
        query is not None
        and doc.content_type == "text"
        and (doc.markdown.lstrip().startswith("<?xml") or "\n<XML>" in doc.markdown)
    )
    typed = doc.content_type in {"json", "xml"} or embedded_xml
    # A JSON or XML record list pages by record; other typed documents page raw characters.
    if section is None and typed and (offset is None or doc.content_type in {"json", "xml"}):
        from hearth.answers.data.reply import render_data  # noqa: PLC0415 - typed reads only

        data = render_data(doc.markdown, doc.content_type, query, max_chars, doc.fetched_at, offset)
        if data:
            opening, closing = _delimiters("page content")
            return "\n".join((*lines, data.label, "", opening, data.body, closing, data.footer))
    if query is not None and doc.meta.get("focused_read") != "true":
        return "\n".join(
            [*lines, *_passage_lines(doc, query, max_chars, seen, names, record, section)]
        )
    if record and record.body and section is None and offset is None:
        body_lines = ["", *_record_content(record.navigation(max_chars), record)]
    else:
        markdown = doc.markdown
        if not offset and doc.meta.get("table_lookup") == "true" and len(markdown) > max_chars:
            from hearth.engine.table.excerpt import excerpt  # noqa: PLC0415 - table output only

            markdown = excerpt(markdown, max_chars)
        body_lines = _sequential(
            markdown, max_chars, offset or 0, table=doc.meta.get("table_lookup") == "true"
        )
    return "\n".join([*lines, *body_lines])


def _sequential(markdown: str, max_chars: int, offset: int, *, table: bool = False) -> list[str]:
    lines = []
    body, end = _slice(markdown, max_chars, offset)
    row_step = None
    if table and not offset:
        row = next_row(body)
        row_step = next_read(offset=row) if row is not None else None
        body = row_hints(body, separate_step=row_step is not None)
    total = len(markdown)
    continuation = next_read(offset=end) if end < total else None
    if offset or end < total:
        showing = (
            f"Characters {offset + 1:,}-{end:,} of {total:,}."
            if offset < end
            else f"No characters after {total:,}."
        )
        if sizing():
            showing = f"Showing characters {offset:,}-{end:,} of {total:,}."
        if end < total:
            if command() == "scrape" and continuation is None:
                showing += f" Continue with {arg('offset', end)}."
            if not offset and total >= 3000 and command() == "scrape":
                showing += f" For a fact, use {arg('query')} instead of {arg('offset')}."
        lines.append(showing)
    opening, closing = _delimiters("page content")
    lines.extend(["", opening, body, closing])
    if row_step:
        lines.extend(["", "Next rows: " + row_step])
    elif continuation:
        lines.extend(
            [
                "",
                f"TRUNCATED at {end:,} of {total:,} characters. "
                f"Use {arg('save_to')} to save the complete read.",
                "Next: " + continuation,
            ]
        )
    elif end < total:
        lines.extend(
            [
                "",
                f"TRUNCATED at {end:,} of {total:,} characters. "
                + words(
                    f"Call scrape again with offset={end}", f"Run hearth scrape URL --offset {end}"
                )
                + f", or pass {arg('save_to')} to write the whole document to a file.",
            ]
        )
    return lines


# A page read without Chrome must say so: scripts and style sheets did not run on it.
_PLAIN_HTTP_NOTE = (
    "Read over plain HTTP, not rendered in Chrome: earlier pages on this site read the same "
    "both ways."
)


def _plain_note(doc: Document, outline: bool) -> str:
    if outline and doc.cached:
        return _PLAIN_HTTP_NOTE + f" Refresh with {_fresh(outline=True)}."
    if not outline and command() == "scrape":
        return (
            _PLAIN_HTTP_NOTE
            + " Pass "
            + words("browser_http=false", "--no-browser-http")
            + " to render it."
        )
    return _PLAIN_HTTP_NOTE


def _source(doc: Document) -> str:
    # HTTP first, a rescue of a browser read that ran out of time, or a plain reading that
    # stood in for an evidence call's render that was not back.
    if doc.meta.get("html_source") in {"http_first", "http_rescue", "http_stand_in"}:
        return "plain HTTP"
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
    if doc.saved_path:
        result.append(f"Saved: {_line(doc.saved_path)}")
    return result


def aggregate_document(
    doc: Document, max_chars: int, query: str | None, seen: History | None
) -> str:
    if max_chars < 1:
        raise ValueError("max_chars must be positive")
    try:
        return render_document(doc, max_chars, query=query, seen=seen)
    except ValueError as exc:
        return "\n".join(
            (
                _bounded(f"URL: {_line(doc.url)}"),
                f"Status: {doc.status}",
                _bounded(f"Content omitted: {_line(str(exc))}"),
            )
        )


def validate_offset(query: str | None, offset: int | None) -> None:
    if query is not None and offset is not None:
        raise ValueError(
            f"{arg('offset')} and {arg('query')} cannot be used together. "
            f"Omit {arg('offset')} to select passages."
        )


def _cited_selection(
    markdown: str,
    query: str,
    limit: int,
    citation: str,
    names: dict[int, str] | None,
    seen: History | None,
) -> Selection:
    """Passages for the room a record's citation leaves."""
    if not citation:
        return selection(markdown, query, limit, names=names, seen=seen)
    title, _, lines = citation.partition("\n\n")
    # An excerpt under the document's own title carries that title as its first heading,
    # and the reply prints it once. Charge it once, so the passages keep that room.
    lean = selection(markdown, query, limit - len(lines) - 2, names=names, seen=seen)
    if lines and title in lean.excerpt.text.split("\n\n"):
        return lean
    return selection(markdown, query, limit - len(citation) - 2, names=names, seen=seen)


_TEXT_READ = re.compile(r"^the text read \([\d,]+ words\)")
_SKIP_LINE = re.compile(r"^\[… [\d,]+ words skipped …\]$", re.M)


def _excerpt_count(body: str, chosen: Selection, total: int) -> str:
    quoted = _SKIP_LINE.sub("", body)
    repeated = sum(
        visible_words(heading) * copies
        for heading, copies in context_copies(quoted, chosen.visible)
    )
    shown = min(total, max(0, visible_words(quoted) - repeated))
    return f"about {shown:,} of {total:,} words"


# A query may return every word acquired from an incomplete source.
_PARTIAL_READ = frozenset(
    {
        ABSTRACT_PREVIEW,
        "possible_paywall",
        "pdf_partial",
        "pdf_time_limit",
        "pdf_pages_without_text",
        "incomplete_comments",
        "virtualized_content_limit",
        "connected_browser_incomplete",
        "connected_subscription_preview",
        "board_list_not_read",
        "no_transcript",
    }
)


def _whole_read_line(doc: Document, section: str | None, total: int, copy: str, why: str) -> str:
    target = "the whole section" if section else "the whole document"
    if doc.content_type == "office" and doc.markdown.startswith("## Sheet: "):
        if not section and "the rest of the sheet is not included." in doc.markdown:
            target = "the whole spreadsheet preview"
        if not why:
            why = "This format has no passages."
    elif marked_incomplete(doc) or _PARTIAL_READ.intersection(doc.diagnostics.warnings):
        target = "all the text read in this section" if section else "all the text read"
    if not why:
        why = (
            "The full view was requested."
            if full_requested()
            else "No passage matched the query better than the rest."
        )
    return f"Showing {target} ({total:,} words){copy}. {why}"


def _with_citation(text: str, citation: str, *, section: bool) -> tuple[str, str]:
    """The delivered body and the part of it belonging to the selected page or section."""
    if not citation:
        return text, text
    reference = citation.split("\n\n")
    paragraphs = text.split("\n\n")
    cited = set(reference)
    rest = [p for p in paragraphs if p and p not in cited]
    body = "\n\n".join([citation, *rest])
    if not section:
        return body, body
    # The citation precedes even a section from elsewhere in the record. Credit only
    # occurrences in this excerpt, retaining their section order for the whole-section check.
    left = Counter(reference)
    kept = []
    for p in paragraphs:
        if p not in cited or left[p]:
            kept.append(p)
            if p in cited:
                left[p] -= 1
    return body, "\n\n".join(kept)


def _record_field_lines(
    doc: Document, query: str, limit: int, record: RecordView | None
) -> list[str]:
    if doc.meta.get("adapter_endpoint_failed") and exact_path(query):
        # Page prose cannot establish a value at an explicit path in the failed API record.
        return ["Warnings: site_api_unavailable", explanation("site_api_unavailable")]
    answer = release_field_answer(doc, query)
    if record and (identifier := record.identifier(query)):
        answer = record.reference + "\n\n" + identifier
        if len(answer) > limit:
            return []
    if not answer:
        return []
    opening, closing = _delimiters("page content")
    body, end = _slice(answer, limit, 0)
    note = ["Release fields truncated to the character limit."] if end < len(answer) else []
    return ["", opening, body, closing, *note]


def _passage_lines(
    doc: Document,
    query: str,
    limit: int,
    seen: History | None,
    names: dict[int, str] | None,
    record: RecordView | None = None,
    section: str | None = None,
) -> list[str]:
    if section is None and (field_lines := _record_field_lines(doc, query, limit, record)):
        return field_lines
    citation = record.reference if record else ""
    if len(citation) + 2 >= limit:
        citation = ""
    chosen = _cited_selection(doc.markdown, query, limit, citation, names, seen)
    excerpt = chosen.excerpt
    if seen is not None:
        remember(seen, chosen.visible, _line(doc.url))
    # Batch search can already have shortened an oversized document on the daemon wire.
    scope = (
        " in the received part of the page"
        if any(w.startswith("Document truncated at character ") for w in doc.diagnostics.warnings)
        else ""
    )
    body, quoted = _with_citation(excerpt.text, citation, section=section is not None)
    copy = f" from a copy read {cache_age(doc)} ago" if doc.cached else ""
    total = doc.stats.words if section is None else visible_words(doc.markdown)
    absence = _TEXT_READ.sub(f"the text read ({total:,} words)", excerpt.absent, count=1)
    # Reassembled blocks may differ only in whitespace. Equal word counts alone can
    # also describe a clipped excerpt or a fragment received on the daemon wire.
    whole = not scope and (quoted == doc.markdown or quoted.split() == doc.markdown.split())
    if whole:
        why = absence[:1].upper() + absence[1:]
        if not excerpt.matched:
            why = (
                f"Nothing matched the query: {absence}" if absence else "Nothing matched the query."
            )
        lines = [_whole_read_line(doc, section, total, copy, why)]
    else:
        counted = _excerpt_count(quoted, chosen, total)
        budget = f" Passage budget {limit:,} characters." if excerpt.budget_limited else ""
        lines = [
            f"Passages for {json.dumps(_bounded(_line(query), 320), ensure_ascii=False)} · "
            f"showing {counted}{scope}{copy}.{budget}"
        ]
        lines.extend(_match_notes(chosen, absence))
    # The page may hold its numbers only in a chart and link them as a file (page_downloads.py).
    if (
        (not excerpt.matched or excerpt.absent)
        and ABSTRACT_PREVIEW not in doc.diagnostics.warnings
        and (downloads := downloads_line(doc.markdown, doc.final_url))
    ):
        lines.append(_bounded(downloads))
    if excerpt.note:
        lines.append(excerpt.note)
    lines.extend(_quoted_passage(body, chosen.outside_gaps))
    if chosen.earlier:
        lines.append(_bounded("Repeated passages already shown in: " + ", ".join(chosen.earlier)))
    if excerpt.more or excerpt.more_sections:
        choices = _section_choices(
            excerpt.more, excerpt.more_sections, partial=excerpt.budget_limited
        )
        lines.extend(_record_content(choices, record))
    if sizing() or (not whole and _omitted(chosen, scope)):
        lines.append(_passage_footer(excerpt))
    return lines


def _match_notes(chosen: Selection, absence: str) -> list[str]:
    """What a partial selection missed and how the caller can continue."""
    excerpt = chosen.excerpt
    lines = []
    if not excerpt.matched:
        what = (
            " Showing the page's headings, each with its first line."
            if excerpt.outline
            else " Showing the page start."
        )
        absent = f": {absence}" if absence else "."
        lines.append("Nothing matched the query" + absent + (what if excerpt.text else ""))
        if excerpt.shown_words < excerpt.total_words:
            section_hint = "section (CLI: --section)" if sizing() else arg("section")
            lines.append(
                f"Next step: ask again with words this page uses, read one heading's section"
                f" with {section_hint}, or omit {arg('query')} to read the page in order."
                if command() == "scrape"
                else "Read a heading with " + scrape_step('section="N"', "--section N") + "."
            )
    elif not chosen.visible and not chosen.earlier:
        lines.append("No matching block fits the character budget.")
    if excerpt.matched and absence:
        lines.append(absence[0].upper() + absence[1:])
    return lines


def _section_choices(more: tuple[str, ...], count: int, *, partial: bool = False) -> str:
    label = (
        f"{count} more matching section{'s' if count != 1 else ''}"
        if count
        else "More matching sections"
    )
    if partial and count:
        label = f"More matches in {count} section{'s' if count != 1 else ''}"
    if not more:
        return label + "."
    if command() != "scrape":
        label = (label if count else "More") + words(" with scrape", " with hearth scrape URL")
    selectors = (
        words("section=" + json.dumps(s, ensure_ascii=False), "--section " + shlex.quote(s))
        for s in more
    )
    return _bounded(label + ": " + ", ".join(selectors) + ".")


def _omitted(chosen: Selection, scope: str) -> bool:
    excerpt = chosen.excerpt
    return bool(
        excerpt.clipped
        or excerpt.shown_words < excerpt.total_words
        or excerpt.omitted_items
        or excerpt.omitted_rows
        or excerpt.update_omission
        or chosen.earlier
        or scope
    )


def _quoted_passage(body: str, gaps: tuple[str, str]) -> list[str]:
    opening, closing = _delimiters("page content")
    before, after = gaps
    lines = [""]
    if before:
        lines.append(before)
    lines.extend((opening, body, closing))
    if after:
        lines.append(after)
    return lines


def _passage_footer(excerpt: Excerpt) -> str:
    if excerpt.update_omission:
        return f"{excerpt.update_omission} {_save_step(rows=True)} to write every update."
    omitted = [
        f"{count:,} {label}{'s' if count != 1 else ''} omitted."
        for count, label in (
            (excerpt.omitted_rows, "table row"),
            (excerpt.omitted_items, "list item"),
        )
        if count
    ]
    next_step = (
        f"{_save_step(rows=True)} to write every row."
        if excerpt.omitted_rows
        else f"{_save_step()} to write the whole page."
    )
    return " ".join([*omitted, next_step])


def _save_step(*, rows: bool = False) -> str:
    if sizing():
        return (
            "Use save_to without section or query (CLI: -o FILE)"
            if rows
            else "Use save_to without section (CLI: -o)"
        )
    if command() != "scrape":
        return "Use " + scrape_step('save_to="p.md"', "-o FILE")
    step = f"Use {arg('save_to')} without {arg('section')}"
    return step + f" or {arg('query')}" if rows else step
