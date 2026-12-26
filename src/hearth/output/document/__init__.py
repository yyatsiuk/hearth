"""Document replies, including bounded passages and reply-local duplicate attribution."""

import json
from datetime import UTC
from urllib.parse import urlsplit

from hearth.answers.passages.history import History
from hearth.answers.passages.more import selector_names
from hearth.engine.adapters.official_view import record_view
from hearth.models import Document
from hearth.output.document.from_offset import from_offset
from hearth.output.document.notes import _plain_note, _warning_notes, twins_note
from hearth.output.document.own_chrome import own_chrome_line
from hearth.output.document.passages import (
    UNCHANGED,
    PassageLimits,
    _passage_lines,
    _record_content,
)
from hearth.output.document.section_twins import twins
from hearth.output.document.status import (
    _cached_line,
    _failure,
    _source,
    _status_routes,
    archive_label,
)
from hearth.output.link_text import PageLinks, Shortened, link_edits, link_note
from hearth.output.paging import _slice, slice_shortened
from hearth.output.reply_text import _bounded, _delimiters, _line
from hearth.output.saved_body import html_at_pdf_address, saved_line
from hearth.output.sections import locate, render_outline, section_view, sections
from hearth.output.table_hints import next_row, row_hints
from hearth.output.untrusted_line import untrusted_line
from hearth.output.warning_text import UNFILLED_VALUES, explanation
from hearth.reading.continuation import next_read, save_call, still_loading
from hearth.reading.focus import PDF_REPLY_FULL
from hearth.reply_memo import one_reply
from hearth.shopping import remote_shop_note
from hearth.temporal import document_dates, document_period, requested_period
from hearth.tools.caller import arg, command, sizing, unlock_step, words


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


def _source_lines(doc: Document, query: str | None) -> list[str]:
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
    # The default exit of a read that worked says nothing the reader does not assume.
    if doc.ok and not routes and doc.diagnostics.egress == "direct":
        return lines
    # The network exit, not the reader: "direct" is also a reader tier's name, and a failed
    # browser read showed only "Route: direct" (docs/DESIGN.md section 4, Egress routes).
    route = "Network route: " + _line(doc.diagnostics.egress)
    if routes:
        route += "; also " + ", ".join(_line(name) for name in routes)
    return [*lines, route]


def _label(warnings: tuple[str, ...]) -> str:
    # An agent told `ok` summarized a paywalled article from its preview (benchmark 3, W3).
    if "possible_paywall" in warnings:
        return "PREVIEW ONLY"
    return "INCOMPLETE" if UNFILLED_VALUES in warnings else "ok"


def _head(
    doc: Document, query: str | None = None, *, outline: bool = False, count_words: bool = True
) -> list[str]:
    lines = _source_lines(doc, query)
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
    label = _label(doc.diagnostics.warnings)
    # A reading that stopped once its reply was full does not know the document's totals.
    read = " read" if PDF_REPLY_FULL in doc.diagnostics.warnings else ""
    read = " read so far" if still_loading(doc) else read
    count = f" · {doc.stats.words:,} words{read}" if count_words else ""
    status = f"Status: {label} · {kind} via {_source(doc)}{count} · {when}"
    lines.append(status + _status_routes(doc))
    dates = document_dates(doc)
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
    if doc.meta.get("html_source") in {"http_first", "browser_response"}:
        lines.append(_plain_note(doc, outline))
    if still_loading(doc):
        lines.append("Read while the page was still loading; anything it added later is not here.")
    lines = [_bounded(line) for line in lines]
    if doc.diagnostics.warnings:
        warnings = ", ".join(_line(w) for w in doc.diagnostics.warnings)
        lines.append(_bounded(unlock_step(f"Warnings: {warnings}")))
        lines.extend(_warning_notes(doc, outline=outline))
    lines.extend(own_chrome_line(doc))
    if "archived_copy" in doc.diagnostics.warnings and (unlock := doc.meta.get("live_unlock")):
        live = f"To read the live page, ask the user to run `{_line(unlock)}`."
        lines.append(_bounded(unlock_step(live)))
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


def _outline_block(content: str) -> list[str]:
    """An outline is the page's own headings; it never travels outside the untrusted markers."""
    opening, closing = _delimiters("page outline")
    return [opening, content, closing]


def _page_links(doc: Document, shorten: bool) -> PageLinks | None:
    # Records and data files keep their addresses: their text is not the page's.
    if shorten and doc.ok and record_view(doc) is None:
        return PageLinks.of(doc.url, doc.final_url)
    return None


def _links_note(links: PageLinks | None, used: Shortened) -> list[str]:
    if links and (used.rooted or used.same_page):
        return [_bounded(link_note(links.origin, used))]
    return []


def _picture_lines(
    doc: Document, body: tuple[str, ...], start: int, query: str | None
) -> list[str]:
    if doc.content_type != "pdf" and "<!-- page " not in doc.markdown:
        return []
    from hearth.output.document.scan_pages import picture_lines  # noqa: PLC0415 - PDFs only

    return picture_lines(doc, body, start, query)


@one_reply()
def render_document(  # noqa: PLR0913 - one keyword for each way the reply is shaped
    doc: Document,
    max_chars: int | None = None,
    offset: int | None = None,
    section: str | None = None,
    *,
    query: str | None = None,
    seen: History | None = None,
    default_max_chars: int = 30_000,
    shorten_links: bool = False,
) -> str:
    """The reply for one read; `shorten_links` writes this page's own addresses shorter."""
    requested_chars = max_chars
    max_chars = max_chars if max_chars is not None else default_max_chars
    original = doc
    section_lines: list[str] = []
    start = offset or 0  # Where the reply's text begins in the whole document.

    links = _page_links(original, shorten_links)

    def framed(*body: str, count_words: bool = True, used: Shortened = UNCHANGED) -> str:
        note = _links_note(links, used)
        return "\n".join(
            [
                *_head(original, query, count_words=count_words),
                *_picture_lines(original, body, start, query),
                *section_lines,
                *note,
                *body,
            ]
        )

    if not doc.ok:
        return framed()
    saved_path = doc.saved_path
    record = record_view(doc)
    names = None
    if section is not None:
        try:
            outline, part = locate(doc.markdown, section)
            start += part.start
            doc, where = section_view(doc, outline, part)
            if query is not None and not saved_path:
                # Passage locations refer to the whole page even when only one section
                # was ranked. The suggested follow-up omits the section selector.
                doc = doc.model_copy(update={"meta": {**doc.meta, "from_offset": str(part.start)}})
                absolute = selector_names(outline)
                names = {
                    s.number - part.number + 1: absolute[s.number]
                    for s in outline
                    if part.start <= s.start < part.end
                }
        except ValueError as exc:
            message = _bounded(f"Section: {_line(str(exc))}")
            return framed(*_record_content(message, record))
        section_lines.append(
            f"Section {part.number} of {len(outline)}"
            if record
            else _bounded(untrusted_line(where))
        )
        if same := twins(outline, part, section):
            section_lines.append(twins_note(part, same))
    if saved_path:
        return framed(saved_line(doc, saved_path, section))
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
            return framed(data.label, "", opening, data.body, closing, data.footer)
    if query is not None and doc.meta.get("focused_read") != "true":
        if offset:
            # Passages from the text after an offset: a caller reading on can name what it wants.
            doc = from_offset(doc, offset)
            section_lines.append(f"Passages chosen from the text after offset {offset:,}.")
        limits = PassageLimits.for_read(requested_chars, default_max_chars)
        passages, used = _passage_lines(
            doc,
            query,
            limits,
            seen,
            names,
            record,
            section,
            links=links,
            opens=limits.use_defaults and offset is None,
        )
        # The default passage count already gives the total for the same document.
        counted = (
            limits.use_defaults and section is None and passages[0].startswith("Passages for ")
        )
        return framed(*passages, count_words=not counted, used=used)
    if record and record.body and section is None and offset is None:
        body, used = ["", *_record_content(record.navigation(max_chars), record)], UNCHANGED
    else:
        body, used = _whole_reply(doc, max_chars, offset or 0, links)
    return framed(*body, used=used)


def _whole_reply(
    doc: Document, max_chars: int, offset: int, links: PageLinks | None
) -> tuple[list[str], Shortened]:
    table = doc.meta.get("table_lookup") == "true"
    markdown = doc.markdown
    if not offset and table and len(markdown) > max_chars:
        from hearth.engine.table.excerpt import excerpt  # noqa: PLC0415 - table output only

        markdown = excerpt(markdown, max_chars)
    read = ""
    if PDF_REPLY_FULL in doc.diagnostics.warnings:
        pages = f"{doc.meta.get('pdf_first_page')}-{doc.meta.get('pdf_last_page')}"
        read = f" read from pages {pages}"
    return _sequential(
        markdown, max_chars, offset, table=table, links=None if table else links, read=read
    )


def _sequential(
    markdown: str,
    max_chars: int,
    offset: int,
    *,
    table: bool = False,
    links: PageLinks | None = None,
    read: str = "",
) -> tuple[list[str], Shortened]:
    """The page from `offset`, and which short link forms it uses; `read` qualifies the
    totals of a text that is only part of the document.

    `max_chars` counts the characters shown; every printed offset and total counts the stored
    text, so an agent that continues from a printed offset misses and repeats nothing.
    """
    lines = []
    used = UNCHANGED
    if links and (edits := link_edits(markdown, links)):
        body, end, used = slice_shortened(markdown, max_chars, offset, edits)
    else:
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
            f"Characters {offset + 1:,}-{end:,} of {total:,}{read}."
            if offset < end
            else f"No characters after {total:,}."
        )
        if sizing():
            showing = f"Showing characters {offset:,}-{end:,} of {total:,}{read}."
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
                f"TRUNCATED at {end:,} of {total:,} characters{read}. "
                f"Use {save_call('page.md')} to save the complete read.",
                "Next: " + continuation,
            ]
        )
    elif end < total:
        lines.extend(
            [
                "",
                f"TRUNCATED at {end:,} of {total:,} characters{read}. "
                + words(
                    f"Call scrape again with offset={end}", f"Run hearth scrape URL --offset {end}"
                )
                # As long for MCP as the sentence it replaced, so batch pages keep their text.
                + ", or "
                + words(
                    f"call {save_call('p.md')} to keep the whole read.",
                    "pass -o FILE to write the whole document to a file.",
                ),
            ]
        )
    return lines, used


def aggregate_document(
    doc: Document,
    max_chars: int,
    query: str | None,
    seen: History | None,
    *,
    shorten_links: bool = False,
) -> str:
    if max_chars < 1:
        raise ValueError("max_chars must be positive")
    try:
        return render_document(doc, max_chars, query=query, seen=seen, shorten_links=shorten_links)
    except ValueError as exc:
        return "\n".join(
            (
                _bounded(f"URL: {_line(doc.url)}"),
                f"Status: {doc.status}",
                _bounded(f"Content omitted: {_line(str(exc))}"),
            )
        )
