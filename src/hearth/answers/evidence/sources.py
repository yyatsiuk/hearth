"""Citable search sources and the compact reading receipt around their evidence."""

import re
from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from datetime import date as Day
from urllib.parse import urlsplit

from hearth.answers.evidence.bodies import Standing, archived, standing
from hearth.answers.evidence.kinds import page_kind
from hearth.answers.evidence.official import PRIMARY_MARK, publisher
from hearth.answers.evidence.section import section_quote
from hearth.answers.evidence.subjects import Witness
from hearth.answers.evidence.value_blocks import amount_lists, related_hours_link, supplied_field
from hearth.answers.evidence.values import (
    Amount,
    Figure,
    amount_request,
    figure_date_caption,
    figure_target,
    has_amount,
)
from hearth.answers.evidence.works import work_groups, work_keys
from hearth.answers.passages.blocks import (
    Block,
    assemble,
    blocks,
    table_passages,
    with_table_caption,
)
from hearth.answers.passages.citation import passage_question
from hearth.answers.passages.definitions import with_terms
from hearth.answers.passages.facts import plan_cards
from hearth.answers.passages.preformatted import preformatted_parts
from hearth.answers.passages.ranking import answering_rows
from hearth.answers.passages.select import focus_or_rank, selection
from hearth.engine.adapters.official_view import record_view
from hearth.engine.archive.wayback import snapshot_of
from hearth.engine.content import word_count
from hearth.engine.document.empty_app import WARNING as EMPTY_APP
from hearth.models import BlockInfo, Document, SearchResponse, SearchResult
from hearth.output.document.status import _source, archive_label, cache_age
from hearth.output.link_text import PageLinks, shorten
from hearth.output.reply_text import _line
from hearth.output.sections import fence_after_line
from hearth.policy.host_pause import pause_receipt
from hearth.reading.timing import HOST_QUEUE, NOT_STARTED, READER_QUEUE
from hearth.search.health import PARTIAL_PREFIX, SLOW_PREFIX, coverage_issues, engine_choice_note
from hearth.search.output import _health, format_warning
from hearth.search.result_copies import LeftOut, page_key
from hearth.temporal import (
    RequestPeriod,
    document_dates,
    document_period,
    listing_dates,
    requested_period,
)
from hearth.text.urls import normalize_url
from hearth.text.words import tokens


def _short(text: str, size: int) -> str:
    text = _line(text)
    return text if len(text) <= size else text[: size - 1] + "…"


_PREVIEWS = frozenset({"possible_paywall", "connected_subscription_preview"})


def _method(doc: Document | None) -> str:
    if not doc or not doc.ok:
        return "snippet only"
    method = "first-party API" if doc.tier == "adapter" else _source(doc)
    if method in {"browser", "browser_recovery"}:
        method = "rendered"
    if _PREVIEWS.intersection(doc.diagnostics.warnings):
        method += " · subscription preview"
    if "hidden_text" in doc.diagnostics.warnings:
        method += " · hidden text"  # read from the document, not shown (hidden_text.py)
    if doc.meta.get("read_instead"):
        method += " · copy " + _line(doc.meta["read_instead"])
    if doc.cached:
        held = doc.meta.get("open_page")
        age = f"read {cache_age(doc)} ago" if held else f"cached {cache_age(doc)}"
        return age if method == "cache" else age + " · " + method
    return method


def _archive_marks(marks: str, doc: Document | None, url: str) -> str:
    # For an unread search result, only a dated capture URL can supply a capture time.
    label = archive_label(doc if doc and doc.ok else None, url)
    return marks.replace(" · archived copy", "") + " · " + label if label else marks


def _read_at(doc: Document | None) -> str:
    """Where a reading came from: the copy read instead of the page, else where the page ended.

    Empty when nothing was read. It is not the listed address (`Source.url`), which is also the
    address of the search snippet, nor the page an archive capture copies (`attributed`).
    """
    if not doc or not doc.ok:
        return ""
    return doc.meta.get("read_instead") or doc.final_url


def attributed(read_url: str, listed: str) -> str:
    """The address a claim from a reading belongs to: the page that supplied it.

    A request that redirected is the page it ended on, not the address that redirected (two
    resellers that land on one publisher are one publisher, and a publisher's address that
    lands on a reseller is the reseller; redirect audit, 2026-12-20). An archive
    capture is its original page, read at the archive's address. An unread listing and a
    listing that is itself an archive address stay at the address listed.
    """
    if not read_url or archived(listed):
        return listed
    capture = snapshot_of(read_url)
    return capture.original if capture else read_url


def _address_lines(doc: Document | None, url: str) -> str:
    """The address a header shows: the page read, then the address that led there.

    A copy read instead of the page keeps the listed address and the copy label of `_method`;
    a redirect inside one page (a slash, a scheme, a tracking parameter) leaves it alone."""
    read_url = _read_at(doc)
    landed = attributed(read_url, url)
    if (doc and doc.meta.get("read_instead")) or page_key(landed) == page_key(url):
        return _line(url)
    return f"{_line(landed)}\nRedirected from {_line(url)}"


def _landed_publisher(doc: Document | None, url: str) -> bool:
    if not doc or not doc.ok:
        return True
    landed = doc.meta.get("read_instead") or doc.final_url
    if capture := snapshot_of(landed):
        # Recovery checks the original address when it accepts an archive (L11b).
        landed = capture.original
    return publisher(page_key(landed)[0]) == publisher(page_key(url)[0])


# Match code spans first so a link written as an example stays literal. An API
# link can itself have a code-formatted label, e.g. [`MissingAlias`](...).
_INLINE_LINK = re.compile(
    r"(?<!`)(?P<ticks>`+)(?!`)[\s\S]*?(?<!`)(?P=ticks)(?!`)"
    r"|\[(?P<label>[^\[\]\n]+)\]\([^()\s]+\)"
)


def _visible_links(markdown: str, question: str = "") -> str:
    # Keep the label as read and the source URL in its header.
    if "](" not in markdown:
        return markdown
    parts: list[str] = []
    prose: list[str] = []

    previous = ""

    def flush() -> None:
        nonlocal previous
        paragraph = "".join(prose)
        if "](" in paragraph and not (
            question and related_hours_link(paragraph, previous, question)
        ):
            paragraph = _INLINE_LINK.sub(lambda m: m["label"] or m[0], paragraph)
        parts.append(paragraph)
        previous = paragraph
        prose.clear()

    fence = None
    for line in markdown.splitlines(keepends=True):
        after = fence_after_line(fence, line.rstrip("\r\n"))
        if fence is None and after is None and line.strip() and not line.startswith(("    ", "\t")):
            prose.append(line)
        else:
            if prose:
                flush()
            parts.append(line)
        fence = after
    if prose:
        flush()
    return "".join(parts)


_STANZA_BREAK = re.compile(r"\r?\n[ \t]*\r?\n(?=\S)")


def _stanzas(block: Block) -> Iterator[Block]:
    """A configuration entry can appear in both a short example and a whole schema."""
    opening, _, rest = block.text.partition("\n")
    body, _, closing = rest.rpartition("\n")
    marker = fence_after_line(None, opening)
    cuts = list(_STANZA_BREAK.finditer(body))
    if (
        not cuts
        or not marker
        or opening.strip()[len(marker) :].strip().lower() not in {"", "yaml", "yml"}
        or fence_after_line(marker, closing)
    ):
        yield block
        return
    # Untagged fences can contain programs or multiline strings. Require a
    # mapping throughout, including the bracketed optional fields in schema docs.
    keys = [
        line
        for line in body.splitlines()
        if line and not line[0].isspace() and not line.startswith("#")
    ]
    if not keys or not all(re.match(r"(?:\[\s*)?[\w.-]+\s*:", line) for line in keys):
        yield block
        return
    start = 0
    word_start = block.word_start
    for cut in [*cuts, None]:
        part = body[start : cut.start() if cut else len(body)]
        text = f"{opening}\n{part}\n{closing}"
        # Reopened fences are display markup. Charge only words at original positions.
        words = word_count(part)
        if start == 0:
            words += word_count(opening)
        if cut is None:
            words += word_count(closing)
        yield replace(
            block,
            text=text,
            source=text,
            words=words,
            word_start=word_start,
            start=block.start + (len(opening) + 1 + start if start else 0),
        )
        if cut:
            start = cut.end()
        word_start += words


def _page(
    original: tuple[Block, ...],
    question: str,
    limit: int,
    max_chars: int,
    *,
    dated: bool,
    amount: Amount | None,
) -> tuple[Block, ...]:
    page: list[Block] = []
    for i, b in enumerate(original):
        if b.kind == "code":
            for stanza in _stanzas(b):
                page.extend(preformatted_parts(stanza, max_chars, chunk_chars=limit) or (stanza,))
        elif dated and b.kind == "table":
            page.append(with_table_caption(original, i, extra_qualifier=figure_date_caption))
        else:
            page.append(b)
    prepared = tuple(page)
    if not amount:
        return answering_rows(prepared, question, limit)
    # Generic keyword matches can discard the price row before cross-source scoring.
    # For amount questions let the rows with an actual amount enter the comparison.
    return tuple(
        block
        for unit in table_passages(prepared, limit)
        for block in unit
        if has_amount(amount, assemble((block,))[0], question)
    )


def _focused_figures(page: tuple[Block, ...], figure: Figure) -> tuple[Block, ...]:
    observations = [(b, figure.values(assemble((b,))[0])) for b in page if b.kind == "table"]
    relevant = {b for b, values in observations if values}
    if not relevant:
        return page if figure.kind == "stores" else ()
    # A numbered row equal to the requested count is not the requested cohort.
    if figure.cohort > 1 and len({v.field for _, values in observations for v in values}) == 1:
        return ()
    # Keep any supporting prose from the shared selector alongside the matching table.
    return tuple(b for b in page if b.kind != "table" or b in relevant)


@dataclass(frozen=True, slots=True)
class Source:
    header: str
    title: str
    page: tuple[Block, ...]
    snippet: str
    words: int
    read: bool
    adapter: bool
    url: str = ""
    partial_record: bool = False
    lookup: str = ""
    unrequested: bool = False
    focused: bool = False
    primary: bool = False
    unread: str = ""
    page_date: str = ""
    snippet_date: str = ""
    whole: str = ""  # the whole reading as a reply shows it (links as their labels)
    own: bool = False  # the publishing body's own page (evidence_bodies.py)
    government: bool = False  # a government page for a government figure, not named
    later: str = ""  # after fresher pages: "archived", "past" or "old" (evidence_bodies.py)
    section_quote: bool = False
    work: int | None = None
    passage_query: str = ""
    read_url: str = ""  # where the reading came from, an archive capture's own address included
    links: PageLinks | None = None  # the page's own address, for its footnote marks

    def shown(self, text: str) -> str:
        """`text` of this page as the reply prints it (footnote marks lose their address)."""
        return shorten(text, self.links).text if self.links else text

    @property
    def supplier(self) -> str:
        """The address a quotation from the page read belongs to (`attributed`). The listed
        `url` stays the address of the search snippet and of the request."""
        return attributed(self.read_url, self.url)


def missing_primary(items: Sequence[Source]) -> str:
    """Name one unread owning page, preferring the named publisher to a government listing."""
    missing = [
        i for i, item in enumerate(items) if item.unread and (item.primary or item.government)
    ]
    if not missing:
        return ""
    i = min(missing, key=lambda index: not items[index].primary)
    item = items[i]
    url = _line(item.url)
    ref = url if len(url) <= 160 else f"[{i + 1}] {_short(page_key(url)[0], 60)}"
    return f"Primary page unread ({item.unread}) · {ref}"


def _dates(
    doc: Document | None, item: SearchResult, request: RequestPeriod | None
) -> tuple[str, str, str]:
    dates = document_dates(doc) if doc and doc.ok else ()
    parts = [
        value.period.label
        if value.kind == "Published"
        else value.label.replace("Updated:", "updated", 1)
        for value in dates
    ]
    listed_period, listed_date = listing_dates(item)
    if listed_date and all(d.period.label != listed_date.period.label for d in dates):
        value = listed_date.period.label
        parts.append("listing " + value if parts else value)
    period = document_period(dates)
    if not period and listed_period and listed_period.explicit:
        parts.append(listed_period.label)
    if (
        request
        and (stated := period or listed_period or listed_date)
        and (note := request.note(stated))
    ):
        parts.append(note)
    page_date = period or (dates[-1] if dates else None) or listed_date or listed_period
    snippet_date = listed_date or listed_period
    return (
        " · " + ", ".join(parts) if parts else "",
        page_date.period.label if page_date else "",
        snippet_date.period.label if snippet_date else "",
    )


def _standing(
    item: SearchResult,
    doc: Document | None,
    question: str,
    page_date: str,
    today: Day,
    unlabeled: str,
) -> tuple[Standing, bool]:
    same = _landed_publisher(doc, item.url)
    marked = same and item.title.startswith(PRIMARY_MARK)
    read = doc if doc and doc.ok else None
    stand = standing(
        read.final_url if read and not same else item.url,
        (item.title if same else "") or (read.title or "" if read else ""),
        question,
        record=marked,
        page_date=page_date,
        markdown=read.markdown if read else "",
        today=today,
        site_name=read.meta.get("site_name", "") if read else "",
    )
    primary = stand.own or marked
    marks = _archive_marks(stand.marks, doc, item.url)
    if not (primary or stand.government) and (read or item.snippet):
        kind = page_kind(item, read) or unlabeled
        if kind:
            marks += " · " + kind
    return replace(stand, marks=marks), primary


def _unread_reason(doc: Document | None, partial_record: bool) -> str:
    if doc is None:
        return "outside page limit"
    if not doc.ok:
        return _reason(doc)
    return "full text unavailable" if partial_record else ""


def _cited_passage(
    section: tuple[Block, ...], visible: str, question: str, local_query: str, room: int
) -> tuple[Block, ...]:
    if supplied_field(section, question) or (not section and local_query != question):
        # The field may name the document without answering the question. Give its
        # reading the same within-page selection as scrape, within this source's share.
        pick = selection(visible, local_query, room)
        if pick.excerpt.matched and pick.visible:
            return pick.visible
    return section


def sources(
    response: SearchResponse,
    docs: Sequence[Document],
    limit: int,
    *,
    max_chars: int = 30_000,
    question: str | None = None,
    amounts: bool = True,
    today: Day | None = None,
) -> list[Source]:
    """`amounts=False` leaves out the requested amount's filter (evidence.render)."""
    result = []
    question = response.query if question is None else question
    today = today or datetime.now(UTC).date()
    request = requested_period(question)
    figure = figure_target(question)
    amount = amount_request(question) if amounts else None
    unlabeled = (
        "ownership unverified"
        if not figure and (amount or re.search(r"\bhours?\b", question, re.I))
        else ""
    )
    rows_query = figure.row_query() if figure else question
    # Structured answers need room for the row and its labels; leave space for other readings.
    share = max_chars // max(1, sum(doc.ok for doc in docs))
    works = work_groups(
        {
            i: work_keys(item.url, docs[i] if i < len(docs) else None, item.snippet)
            for i, item in enumerate(response.results)
        }
    )
    for i, item in enumerate(response.results):
        doc = docs[i] if i < len(docs) else None
        markdown = doc.markdown if doc and doc.ok else ""
        date, page_date, snippet_date = _dates(doc, item, request)
        title = _short(item.title or (doc.title if doc and doc.ok else "") or "Untitled", 160)
        unrequested = bool(doc and doc.block and doc.block.kind in _UNREQUESTED)
        stand, primary = _standing(item, doc, question, page_date, today, unlabeled)
        marks = stand.marks
        head = f"[{i + 1}] {title}{date}{marks} · {_method(doc)}\n{_address_lines(doc, item.url)}"
        record = record_view(doc) if doc and doc.ok else None
        partial_record = record is not None and not record.body
        if record:
            head += "\n" + record.reference
        if partial_record:
            head += "\nFull text was not read."
        doc_title = doc.title if doc and doc.ok else ""
        heading = markdown.partition("\n")[0].lstrip("# ") if markdown.startswith("#") else ""
        subject = " ".join(dict.fromkeys(filter(None, (title, doc_title, heading))))
        local_query = passage_question(question, markdown, doc_title or "")
        lookup = markdown if doc and doc.meta.get("table_lookup") == "true" else ""
        links = None
        if doc and doc.ok and record is None:  # a record keeps its addresses
            links = PageLinks.footnotes(doc.url, doc.final_url)
            lookup = shorten(lookup, links).text
        visible = lookup or _visible_links(markdown, question)
        original = (
            tuple(amount_lists(blocks(visible, limit), question, limit, money=amount == "money"))
            if not lookup
            else ()
        )
        page = _page(
            original, rows_query, limit, max_chars, dated=figure is not None, amount=amount
        )
        room = max(0, share - len(head) - 2)
        focused, page = focus_or_rank(original, local_query, room, ranked_page=page)
        if figure and figure.kind == "price":
            # A price card can put a short description and a promotion above the price.
            focused = plan_cards(original, question, room, price_lead=3) or focused
        if focused and figure and figure.kind in {"bag", "holdings", "stores"}:
            focused = _focused_figures(focused, figure)
        if amount and focused and not has_amount(amount, assemble(focused)[0], question):
            focused = ()
        # A selected column or row is more precise than the whole table under its heading.
        section = (
            section_quote(
                original, local_query, max_chars, exact=bool(focused), field_room=min(limit, room)
            )
            if not (figure or amount)
            else ()
        )
        if room and not (figure or amount or lookup):
            section = _cited_passage(section, visible, question, local_query, room)
        result.append(
            Source(
                head,
                # A heading supplies the matched words when only the body supplies the fact.
                subject + (" " + " ".join(h.title for h in section[0].path) if section else ""),
                section or focused or with_terms(page, question),
                _line(item.snippet),
                word_count(markdown),
                bool(doc and doc.ok),
                bool(doc and doc.ok and doc.tier == "adapter"),
                item.url,
                partial_record,
                lookup,
                unrequested,
                bool(section or focused),
                primary,
                _unread_reason(doc, partial_record),
                page_date,
                snippet_date,
                whole=(shorten(visible, links).text if links else visible).strip(),
                own=stand.own,
                government=stand.government,
                later=stand.later,
                section_quote=bool(section),
                work=works[i],
                passage_query=local_query,
                read_url=_read_at(doc),
                links=links,
            )
        )
    return _bodies_without_amounts(result, docs, question, limit, max_chars, amount)


def _bodies_without_amounts(
    items: list[Source],
    docs: Sequence[Document],
    question: str,
    limit: int,
    max_chars: int,
    amount: Amount | None,
) -> list[Source]:
    """The body's own page about the asked thing is offered although it lacks the amount the
    question implies, when no page of that body read states one (the state's rate table
    page links its CSV; 2026-11-26). A body page that states the amount still wins."""
    if not amount:
        return items
    stating = {
        publisher(page_key(it.supplier)[0]) for it in items if it.own and it.read and it.page
    }
    out = []
    for i, item in enumerate(items):
        domain = publisher(page_key(item.supplier)[0])
        if item.own and item.read and not item.page and not item.lookup and domain not in stating:
            original = blocks(_visible_links(docs[i].markdown), limit)
            page = _page(original, question, limit, max_chars, dated=False, amount=None)
            out.append(replace(item, page=page, focused=False))
            continue
        out.append(item)
    return out


_UNREQUESTED = {
    HOST_QUEUE: "hearth did not ask yet while waiting for host admission (including pacing)",
    READER_QUEUE: "hearth did not ask yet because its readers were busy",
    NOT_STARTED: "read window ended before hearth asked",
}


_UNSEARCHED = BlockInfo(
    kind=EMPTY_APP,
    evidence="The page is a search or map app and nothing was searched in it.",
    suggestion="Read a location page of the same site, or another source.",
)


def disagreement_witnesses(items: Sequence[Source]) -> dict[int, Witness]:
    """What a "Sources differ" line says about each source: its title and address (whose
    value it is), its own date, and whether it is the publishing body's own."""
    return {
        i: Witness(
            about=" ".join(dict.fromkeys((item.title, item.url, item.supplier))),
            date=item.page_date or item.snippet_date,
            own=item.primary,
            work=item.work,
        )
        for i, item in enumerate(items)
    }


_EMPTY_TEXT = BlockInfo(
    kind="empty_text", evidence="No readable text.", suggestion="Read separately."
)


def usable(docs: Sequence[Document], *, named: bool = False) -> list[Document]:
    """A search app read before anything was searched is no reading (engine/document/empty_app.py).

    Its "no results" line was nearly reported as "no 24-hour pharmacy in Denver"
    (2026-11-26); an evidence reply lists such a page as unread instead of quoting it.
    """
    readings = []
    for doc in docs:
        problem = None
        if doc.ok and EMPTY_APP in doc.diagnostics.warnings:
            problem = _UNSEARCHED
        elif named and doc.ok and not doc.markdown.strip():
            problem = _EMPTY_TEXT
        readings.append(
            doc.model_copy(update={"status": "error", "block": problem}) if problem else doc
        )
    return readings


_READ_REASONS = {
    **_UNREQUESTED,
    "daemon_reply_timeout": "timeout waiting for hearth's reply",
    # "Enough sources" described the call's decision to stop waiting, not the page.
    "enough_sources": "not waited for",
    "empty_text": "no readable text",
    EMPTY_APP: "search app, nothing searched",
}


def _reason(doc: Document) -> str:
    kind = _short(doc.block.kind, 28) if doc.block else ""
    if kind in _READ_REASONS:
        return _READ_REASONS[kind]
    if doc.status == "error" and (
        kind == "timeout"
        or any(w in (doc.error or "").lower() for w in ("timeout", "timed out", "deadline"))
    ):
        timing = _short(doc.meta.get("timeout_timing", ""), 96)
        return f"timeout ({timing})" if timing else "timeout"
    detail = kind or (f"HTTP {doc.http_status}" if doc.http_status else "")
    if "copy_not_awaited" in doc.diagnostics.warnings:
        detail += "; `scrape` tries the archive"
    return f"{doc.status} ({detail})" if detail and detail != doc.status else doc.status


# Copies left out of a reply are named, up to this many; the rest are counted.
_LEFT_OUT_NAMED = 3


def _left_out(response: SearchResponse, left_out: Sequence[LeftOut]) -> str:
    """The addresses left out as copies of a result shown, each with the result it copies."""
    places = {result.url: i for i, result in enumerate(response.results, 1)}

    def of(url: str) -> str:
        return f"[{places[url]}]" if url in places else _short(_line(url), 60)

    named = [f"{_short(_line(c.url), 100)} (of {of(c.of)})" for c in left_out[:_LEFT_OUT_NAMED]]
    if len(left_out) > _LEFT_OUT_NAMED:
        named.append(f"+{len(left_out) - _LEFT_OUT_NAMED} more")
    return " · copies left out: " + ", ".join(named)


def receipt(
    response: SearchResponse, docs: Sequence[Document], left_out: Sequence[LeftOut] = ()
) -> str:
    total = len(response.results)
    read = sum(doc.ok for doc in docs)
    groups: dict[str, list[str]] = defaultdict(list)
    for i, doc in enumerate(docs, 1):
        if not doc.ok:
            host: str | None
            if pause := pause_receipt(doc):
                host, reason = pause
            else:
                try:
                    host = urlsplit(response.results[i - 1].url).hostname
                except ValueError:
                    host = None
                reason = _reason(doc)
            label = f"[{i}]" + (" " + _short(host, 26) if host else "")
            groups[reason].append(label)
    unread = [f"{', '.join(ids)} {reason}" for reason, ids in groups.items()]
    if total > len(docs):
        last = f"-[{total}]" if total > len(docs) + 1 else ""
        unread.append(f"[{len(docs) + 1}]{last} outside page limit")
    text = f"{total} results · {read} page{'s' if read != 1 else ''} read"
    if unread:
        text += " · unread: " + ", ".join(unread)
    return text + (_left_out(response, left_out) if left_out else "")


def health(response: SearchResponse) -> str:
    issues = coverage_issues(response)
    noteworthy = [
        e
        for e in response.engines
        if not e.ok or (e.reason or "").startswith((SLOW_PREFIX, PARTIAL_PREFIX, "no results"))
    ]
    off = engine_choice_note(response)
    if not issues and not response.warnings and not noteworthy and not off:
        return ""
    details = [*noteworthy, *(e for e in response.engines if e not in noteworthy)]
    engines = ", ".join(_short(_line(e.name) + _health(e), 90) for e in details[:4])
    if len(details) > 4:
        engines += f", +{len(details) - 4} more"
    warnings = _short(" · ".join(format_warning(w) for w in response.warnings), 240)
    label = (
        "Search degraded: " + "; ".join(issues)
        if issues
        else "Search warning"
        if response.warnings
        else "Engine health"
    )
    return "\n" + " · ".join(filter(None, (label, off, engines, warnings)))


def _related_links(docs: Sequence[Document], question: str) -> tuple[tuple[str, list[int]], ...]:
    """Question-matching destinations linked by more than one of the pages read."""
    read = {d.url for d in docs if d.ok} | {d.final_url for d in docs if d.ok}
    terms = {t for t in tokens(question) if len(t) >= 3}
    origins: dict[str, list[int]] = defaultdict(list)
    for i, doc in enumerate(docs):
        if doc.ok:
            for url in dict.fromkeys(doc.links):
                if url not in read:
                    origins[url].append(i)

    ranked = []
    for url, refs in origins.items():
        if len(refs) < 2 or len(url) > 240 or re.search(r"[\s<>?#]", url):
            continue
        try:
            parts = urlsplit(normalize_url(url))
        except (ValueError, UnicodeError):
            continue
        # A publisher repeating its own name in news slugs adds no topic match.
        publisher = (parts.hostname or "").split(".")
        hits = terms.intersection(re.findall(r"[^\W_]+", parts.path.casefold())).difference(
            publisher
        )
        if len(hits) >= 2 and not all(s.isdigit() for s in hits):
            ranked.append((len(hits), len(refs), url, refs))
    ranked.sort(key=lambda entry: (-entry[0], -entry[1]))
    return tuple((url, refs) for _, _, url, refs in ranked)


def linked_sources(
    docs: Sequence[Document], items: Sequence[Source], question: str, budget: int, *, compound: bool
) -> tuple[str, tuple[int, ...]]:
    """A shared reference with a listing can supply evidence itself; others are leads."""
    listings = {item.url: i for i, item in enumerate(items)}
    lines: list[str] = []
    cited: tuple[int, ...] = ()
    related = _related_links(docs, question) if compound else ()
    for url, refs in related:
        if url in listings:
            i = listings[url]
            if not cited and items[i].snippet:
                cited = (i,)
            continue
        line = f"Linked by {', '.join(f'[{r + 1}]' for r in refs)}: {url}"
        if len(lines) < 2 and len(line) <= budget:
            lines.append(line)
            budget -= len(line) + 1
    return "\n".join(lines) or _linked_file(docs, items, budget), cited


def _linked_file(docs: Sequence[Document], items: Sequence[Source], budget: int) -> str:
    """A landing page can lead straight to a document whose first read did not finish."""
    for item in items[:3]:
        url = item.url
        if (
            item.read
            or not url.casefold().endswith(".pdf")
            or len(url) > min(240, budget)
            or re.search(r"[\s<>?#]", url)
        ):
            continue
        try:
            normalize_url(url)
        except (ValueError, UnicodeError):
            continue
        for i, doc in enumerate(docs, 1):
            if doc.ok and url in doc.links:
                line = f"Full document linked by [{i}] (unread): {url}"
                if len(line) <= budget:
                    return line
    return ""


def sparse_listings(response: SearchResponse, question: str) -> bool:
    # Long, specific news queries can match different events on individual keywords.
    terms = set(tokens(question)) - {"which", "who", "where", "did", "does", "was", "were"}
    listings = [item for item in response.results if item.snippet]
    if len(terms) < 6 or not listings:
        return False
    return (
        sum(
            2 * len(terms.intersection(tokens(item.title + " " + item.snippet))) >= len(terms)
            for item in listings
        )
        < 2
    )
