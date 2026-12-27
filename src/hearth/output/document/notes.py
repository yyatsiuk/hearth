"""The wording of a read's warning notes and passage navigation."""

import json
import shlex
from collections.abc import Sequence

from hearth.answers.passages.excerpt import Excerpt, Selection
from hearth.models import Document
from hearth.output.document.from_offset import base_offset
from hearth.output.reply_text import _bounded, _line
from hearth.output.sections import Section
from hearth.output.untrusted_line import untrusted_line, untrusted_url
from hearth.output.warning_text import (
    ABSTRACT_PREVIEW,
    explanation,
)
from hearth.reading.continuation import next_read, save_call
from hearth.reading.focus import PDF_REPLY_FULL, PDF_SEARCH
from hearth.tools.caller import arg, command, save_step, scrape_step, sizing, words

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
    # A file read through the person's Chrome (connected_browser/files.py).
    "connected_file_end_unconfirmed": (
        "The site did not say how long this file is, so a connection that dropped would not "
        "show: rows or text at its end may be missing."
    ),
    "possible_paywall": (
        "Likely subscription preview: the article itself was not read. Say so in your answer, "
        "and use the preview only for what it states."
    ),
    # A closed posting must not pass for an open job (posting_facts.py).
    "posting_expired": 'Posting expired: the page says "{posting_expired}"',
    # The text is in the page's document but was not on screen (engine/extract/hidden_text.py);
    # a page can plant text no person sees, so the note travels with the text.
    "hidden_text": (
        "Hidden text: the page showed almost nothing. {hidden_where} It was read from the "
        "document, not from what the page displays; a person looking at the page may not see it."
    ),
    "thin_content": (
        "Thin content: only {words:,} words were found. The page may be empty, an error "
        "page, or need a login or interaction."
    ),
    # The page's own message asks the reader to wait for its text (engine/extract/wait_notice.py).
    "still_loading": (
        "Still loading: the page was read while it showed a message asking the reader to wait, "
        "so its text is not here yet. {read_again}"
    ),
    # A short page that offers its document by link (engine/extract/document_link.py).
    "document_link": (
        "The text of the document itself is not on this page: it is behind the link "
        "{document_link}. {read_document}"
    ),
    # A long PDF is read a window of pages at a time; the rest needs another request.
    "pdf_partial": "Partial PDF: only pages {span} of {total:,} were {read}{why}",
    # The file was still downloading (engine/direct/unfinished.py).
    "pdf_unfinished": "{unfinished}",
    # The query named a page of a scan (engine/pdf/named.py).
    "pdf_named_page": "{named_note}",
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


_HIDDEN_WHERE = {
    "noscript": "This is the page's noscript block, which a browser shows only with scripts off.",
    "script": "This text stays hidden until the page's script runs.",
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
        "hidden_where": _HIDDEN_WHERE.get(meta.get("hidden_text_source", ""), ""),
        "ocr_pages": _ocr_pages(meta),
        "named_note": _named_note(meta),
        "unfinished": _unfinished_note(meta, longer),
        "read_again": f"Read it again with {fresh}.",
        "document_link": untrusted_url(meta.get("document_link", "")),
        "read_document": words("Read it with scrape(url).", "Read it with hearth scrape URL."),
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
        return fields | {"first": 0, "last": 0, "span": "0-0", "total": 0, "why": "."}
    first, last, total = (
        int(meta[key]) for key in ("pdf_first_page", "pdf_last_page", "pdf_pages")
    )
    if "pdf_read_pages" in meta:
        # Named pages are not the start of the file: go on after the run that begins at them.
        span = meta["pdf_read_pages"]
        named = int(meta.get("pdf_named", "0").partition("-")[0])
        runs = [[int(n) for n in run.split("-")] for run in span.split(", ")]
        last = next((r[-1] for r in runs if r[0] <= named <= r[-1]), runs[0][-1])
    else:
        span = f"{first:,}-{last:,}"
    if "pdf_time_limit" in doc.diagnostics.warnings:
        why = "; parsing timed out." if embedded else "; parsing stopped at the time limit."
        if meta.get("pdf_ocr_pages") == "0":
            why += " OCR returned text for 0 pages."
    elif PDF_REPLY_FULL in doc.diagnostics.warnings:
        why = "; reading stopped once the reply was full."
    elif "pdf_unfinished" in doc.diagnostics.warnings:
        why = "; the later pages had not arrived."
    elif "pdf_named" in meta:
        why = "."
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
    return fields | {"first": first, "last": last, "span": span, "total": total, "why": why}


def _unfinished_note(meta: dict[str, str], longer: str) -> str:
    """How much of the file was here, and whether a next call goes on with it."""
    note = f"Unfinished download: {_line(meta.get('pdf_arrived', 'a part'))} had arrived when the "
    note += "time ran out. "
    if meta.get("pdf_resumes") == "true":
        return note + "hearth keeps it for a few minutes, and the next call downloads the rest."
    return note + f"The next call starts the download again; for more pages use {longer}."


def _named_note(meta: dict[str, str]) -> str:
    """Which positions were read for the page a query named, and how to reach the others."""
    named, total = meta.get("pdf_named", ""), meta.get("pdf_named_total", "")
    if not named:
        return ""
    low = named.partition("-")[0]
    if low.isdecimal() and total.isdecimal() and int(low) > int(total):
        return f"Page {named} was named, but the file has {total} pages; it was read in order."
    note = f"Page {named} was named and read by its position in the file, counting from 1"
    if at := meta.get("pdf_named_at"):
        source = (
            "the file's page labels"
            if meta.get("pdf_named_by") == "label"
            else ("the numbers printed on the pages")
        )
        note += f"; {source} put it at position {at}, read as well."
    else:
        note += "; a number printed on the page may differ."
    if meta.get("pdf_named_on"):
        note += " No text was recognised on it, so reading went on from the start."
    elif low != "1":
        note += f" Earlier pages: {arg('first_page', 1)} with no page number in the query."
    return note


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


# A page read without Chrome must say so: scripts and style sheets did not run on it.
_PLAIN_HTTP_NOTE = (
    "Read over plain HTTP, not rendered in Chrome: earlier pages on this site read the same "
    "both ways."
)
# Chrome asked for the page and hearth read the answer before the page had loaded.
_FIRST_RESPONSE_NOTE = (
    "Read from the HTML the site sent to Chrome, not rendered: pages of this kind carry their "
    "text there. What a script adds is not included."
)


def _plain_note(doc: Document, outline: bool) -> str:
    first = doc.meta.get("html_source") == "browser_response"
    note = _FIRST_RESPONSE_NOTE if first else _PLAIN_HTTP_NOTE
    if outline and doc.cached:
        return note + f" Refresh with {_fresh(outline=True)}."
    if not outline and command() == "scrape":
        return note + " Pass " + words("browser_http=false", "--no-browser-http") + " to render it."
    return note


def _searched_pages(doc: Document) -> str:
    """For a PDF read from its first page to its last with a query: how many pages it searched.

    A partial read says which pages it reached and how to continue in its warning notes.
    """
    pages = doc.stats.pages
    if doc.content_type != "pdf" or not pages or "pdf_partial" in doc.diagnostics.warnings:
        return ""
    return f" · searched all {pages:,} pages" if pages > 1 else " · searched its only page"


def _match_notes(chosen: Selection, absence: str, nothing: str) -> list[str]:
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
        lines.append(nothing + absent + (what if excerpt.text else ""))
        if excerpt.shown_words < excerpt.total_words:
            section_hint = "section (CLI: --section)" if sizing() else arg("section")
            lines.append(
                f"Try words from the page, or read a heading with {section_hint}."
                if command() == "scrape"
                else "Read a heading with " + scrape_step('section="N"', "--section N") + "."
            )
    elif not chosen.visible and not chosen.earlier:
        lines.append("No matching block fits the character budget.")
    if excerpt.matched and absence:
        lines.append(absence[0].upper() + absence[1:])
    return lines


def _window_note(doc: Document, excerpt: Excerpt) -> str:
    """Which page characters a fragment of one long line covers, and where to read around it."""
    if excerpt.window is None:
        return ""
    base = base_offset(doc)
    start, end = (at + base for at in excerpt.window)
    note = f"Showing source characters {start:,} to {end:,}, a fragment of one long line."
    if start and command() == "scrape" and not sizing():
        # An offset read returns a page of text: from one window earlier it holds this fragment.
        around = max(0, start - (end - start))
        note += f" To read the text around it, use {arg('offset', around)} and omit {arg('query')}."
    return note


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


def _passage_footer(excerpt: Excerpt, *, offset: int | None = None) -> str:
    omitted = [
        f"{count:,} {label}{'s' if count != 1 else ''} omitted."
        for count, label in (
            (excerpt.omitted_rows, "table row"),
            (excerpt.omitted_items, "list item"),
        )
        if count
    ]
    if excerpt.update_omission:
        omitted.append(excerpt.update_omission)
    rows = bool(excerpt.omitted_rows)
    save = (
        f"Omit {arg('query')}. Read {arg('offset', offset)}. {save_call('page.md')}"
        if offset is not None
        else _save_step(rows=rows or bool(excerpt.update_omission))
    )
    content = (
        "every update" if excerpt.update_omission else "every row" if rows else "the whole page"
    )
    return " ".join([*omitted, f"{save} to write {content}."])


def _save_step(*, rows: bool = False) -> str:
    if sizing():
        return (
            "Use save_to without section or query (CLI: -o FILE)"
            if rows
            else "Use save_to without section (CLI: -o)"
        )
    if command() != "scrape":
        return "Use " + save_step("p.md", "hearth scrape URL -o FILE")
    step = f"Use {save_call('page.md')} without {arg('section')}"
    return step + f" or {arg('query')}" if rows else step


_TWINS_SHOWN = 6


def twins_note(section: Section, twins: Sequence[Section]) -> str:
    """The sections that share the title a caller asked for, so it can choose one by number."""
    choices = [
        f"{words('section=' + json.dumps(str(s.number)), '--section ' + str(s.number))} "
        f"({untrusted_line(' > '.join(s.path), 90)})"
        for s in twins[:_TWINS_SHOWN]
    ]
    more = len(twins) - len(choices)
    if more > 0:
        choices.append(f"{more} more")
    count = len(twins)
    head = f"{count} other section{'s' if count != 1 else ''} share this title"
    return _bounded(f"{head}; the first was read. Read another with " + ", ".join(choices) + ".")
