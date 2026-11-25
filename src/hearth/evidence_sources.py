"""Citable search sources and the compact reading receipt around their evidence."""

import re
from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from urllib.parse import urlsplit

from hearth.document_output import _line, _source, cache_age
from hearth.engine.adapters.official_view import record_view
from hearth.host_pause import pause_receipt
from hearth.models import Document, SearchResponse, SearchResult
from hearth.passage_blocks import Block, blocks, table_rows
from hearth.passage_preformatted import preformatted_parts
from hearth.policy import normalize_url
from hearth.read_timing import HOST_QUEUE, NOT_STARTED, READER_QUEUE
from hearth.search.features import tokens
from hearth.search_output import _health
from hearth.sections import fence_after_line
from hearth.temporal import (
    RequestPeriod,
    document_dates,
    document_period,
    listing_dates,
    requested_period,
)


def _short(text: str, size: int) -> str:
    text = _line(text)
    return text if len(text) <= size else text[: size - 1] + "…"


def _method(doc: Document | None) -> str:
    if not doc or not doc.ok:
        return "snippet only"
    method = "first-party API" if doc.tier == "adapter" else _source(doc)
    if method in {"browser", "browser_recovery"}:
        method = "rendered"
    if (
        method == "connected_browser"
        and "connected_subscription_preview" in doc.diagnostics.warnings
    ):
        method += " · subscription preview"
    if doc.meta.get("read_instead"):
        method += " · copy " + _line(doc.meta["read_instead"])
    if doc.cached:
        age = f"cached {cache_age(doc)}"
        return age if method == "cache" else age + " · " + method
    return method


# Match code spans first so a link written as an example stays literal. An API
# link can itself have a code-formatted label, e.g. [`MissingAlias`](...).
_INLINE_LINK = re.compile(
    r"(?<!`)(?P<ticks>`+)(?!`)[\s\S]*?(?<!`)(?P=ticks)(?!`)"
    r"|\[(?P<label>[^\[\]\n]+)\]\([^()\s]+\)"
)


def _visible_links(markdown: str) -> str:
    # Keep the label as read and the source URL in its header.
    if "](" not in markdown:
        return markdown
    parts: list[str] = []
    prose: list[str] = []

    def flush() -> None:
        paragraph = "".join(prose)
        if "](" in paragraph:
            paragraph = _INLINE_LINK.sub(lambda m: m["label"] or m[0], paragraph)
        parts.append(paragraph)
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
        words = len(part.split())
        if start == 0:
            words += len(opening.split())
        if cut is None:
            words += len(closing.split())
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


def _page(markdown: str, limit: int, max_chars: int) -> tuple[Block, ...]:
    markdown = _visible_links(markdown)
    page: list[Block] = []
    for b in blocks(markdown, limit):
        if b.kind == "table" and len(b.text) > limit and b.text.count("\n") >= 2:
            page.extend(table_rows(b))
        elif b.kind == "code":
            for stanza in _stanzas(b):
                page.extend(preformatted_parts(stanza, max_chars, chunk_chars=limit) or (stanza,))
        else:
            page.append(b)
    return tuple(page)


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


def _dates(doc: Document | None, item: SearchResult, request: RequestPeriod | None) -> str:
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
    return " · " + ", ".join(parts) if parts else ""


def sources(
    response: SearchResponse, docs: Sequence[Document], limit: int, *, max_chars: int = 30_000
) -> list[Source]:
    result = []
    request = requested_period(response.query)
    for i, item in enumerate(response.results):
        doc = docs[i] if i < len(docs) else None
        markdown = doc.markdown if doc and doc.ok else ""
        date = _dates(doc, item, request)
        title = _short(item.title or (doc.title if doc and doc.ok else "") or "Untitled", 160)
        unrequested = bool(doc and doc.block and doc.block.kind in _UNREQUESTED)
        head = f"[{i + 1}] {title}{date} · {_method(doc)}\n{_line(item.url)}"
        record = record_view(doc) if doc and doc.ok else None
        partial_record = record is not None and not record.body
        if record:
            head += "\n" + record.reference
        if partial_record:
            head += "\nFull text was not read."
        doc_title = doc.title if doc and doc.ok else ""
        heading = markdown.partition("\n")[0].lstrip("# ") if markdown.startswith("#") else ""
        subject = " ".join(dict.fromkeys(filter(None, (title, doc_title, heading))))
        lookup = markdown if doc and doc.meta.get("table_lookup") == "true" else ""
        result.append(
            Source(
                head,
                subject,
                () if lookup else _page(markdown, limit, max_chars),
                _line(item.snippet),
                len(markdown.split()),
                bool(doc and doc.ok),
                bool(doc and doc.ok and doc.tier == "adapter"),
                item.url,
                partial_record,
                lookup,
                unrequested,
            )
        )
    return result


_UNREQUESTED = {
    HOST_QUEUE: "hearth did not ask yet while waiting for host admission (including pacing)",
    READER_QUEUE: "hearth did not ask yet because its readers were busy",
    NOT_STARTED: "read window ended before hearth asked",
}


def _reason(doc: Document) -> str:
    kind = _short(doc.block.kind, 28) if doc.block else ""
    if kind in _UNREQUESTED:
        return _UNREQUESTED[kind]
    if kind == "daemon_reply_timeout":
        return "timeout waiting for hearth's reply"
    if kind == "enough_sources":
        # "enough sources" read as a property of the page; the call simply stopped waiting.
        return "not waited for"
    if doc.status == "error" and (
        kind == "timeout"
        or any(w in (doc.error or "").lower() for w in ("timeout", "timed out", "deadline"))
    ):
        timing = _short(doc.meta.get("timeout_timing", ""), 96)
        return f"timeout ({timing})" if timing else "timeout"
    detail = kind or (f"HTTP {doc.http_status}" if doc.http_status else "")
    return f"{doc.status} ({detail})" if detail and detail != doc.status else doc.status


def receipt(response: SearchResponse, docs: Sequence[Document]) -> str:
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
    return text


def health(response: SearchResponse) -> str:
    if not response.degraded and not response.warnings:
        return ""
    engines = ", ".join(
        _line(e.name) + _health(e) for e in sorted(response.engines, key=lambda e: e.ok)
    )
    warnings = _short(" · ".join(response.warnings), 120)
    label = "Search degraded" if response.degraded else "Search warning"
    return "\n" + " · ".join(filter(None, (label, _short(engines, 125), warnings)))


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
