"""Citable search sources and the compact reading receipt around their evidence."""

import hashlib
import re
from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlsplit

from hearth.document_output import _line, _source
from hearth.models import Document, SearchResponse
from hearth.passage_blocks import Block, Heading, blocks
from hearth.search_output import _health
from hearth.sections import fence_after_line


def _short(text: str, size: int) -> str:
    text = _line(text)
    return text if len(text) <= size else text[: size - 1] + "…"


def _method(doc: Document | None) -> str:
    if not doc or not doc.ok:
        return "snippet only"
    method = "first-party API" if doc.tier == "adapter" else _source(doc)
    if method in {"browser", "browser_recovery", "connected_browser"}:
        method = "rendered"
    if doc.meta.get("read_instead"):
        method += " · copy " + _line(doc.meta["read_instead"])
    return ("cached · " if doc.cached and method != "cache" else "") + (
        "cached" if method == "cache" else method
    )


def _rows(block: Block) -> Iterator[Block]:
    """Give an oversized table a citable unit per row, carrying its column headings."""
    lines = block.text.splitlines(keepends=True)
    header = "".join(lines[:2])
    # Shared column identity without copying a potentially long header into every row key.
    key = hashlib.blake2s(header.encode("utf-8", "surrogatepass"), digest_size=16).hexdigest()
    words = len(header.split())
    heading = Heading(
        -1 - block.start, 7, lines[0].strip(), header.rstrip(), block.word_start, words, table=True
    )
    start, word_start = block.start + len(header), block.word_start + words
    for line in lines[2:]:
        row = line.rstrip("\r\n")
        words = len(row.split())
        yield Block(
            row,
            "table",
            start,
            word_start,
            words,
            (*block.path, heading),
            joiner="\n",
            source=key + ":" + row,
        )
        start += len(line)
        word_start += words


_INLINE_LINK = re.compile(r"\[([^\[\]\n]+)\]\(https?://[^()\s]+\)")


def _visible_links(markdown: str) -> str:
    # Keep the label as read and the source URL in its header. Literal Markdown
    # in examples, and lines containing inline code, retain their exact spelling.
    if "](" not in markdown:
        return markdown
    parts = []
    fence = None
    for line in markdown.splitlines(keepends=True):
        after = fence_after_line(fence, line.rstrip("\r\n"))
        if fence is None and after is None and "`" not in line and not line.startswith("    "):
            parts.append(_INLINE_LINK.sub(r"\1", line))
        else:
            parts.append(line)
        fence = after
    return "".join(parts)


def _page(markdown: str, limit: int) -> tuple[Block, ...]:
    markdown = _visible_links(markdown)
    page: list[Block] = []
    for b in blocks(markdown, limit):
        if b.kind == "table" and len(b.text) > limit and b.text.count("\n") >= 2:
            page.extend(_rows(b))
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


def _date(value: str) -> str:
    try:
        return datetime.fromisoformat(value).date().isoformat()
    except ValueError:
        return ""


def _dates(doc: Document | None, listing: str | None) -> str:
    meta = doc.meta if doc and doc.ok else {}
    published = _date(meta.get("published_time", ""))
    modified = _date(meta.get("modified_time", ""))
    dates = [published] if published else []
    if modified:
        dates.append("updated " + modified)
    if listing and (_date(listing) or listing) not in (published, modified):
        dates.append(("listing " if dates else "") + _short(listing, 40))
    return " · " + ", ".join(dates) if dates else ""


def sources(response: SearchResponse, docs: Sequence[Document], limit: int) -> list[Source]:
    result = []
    for i, item in enumerate(response.results):
        doc = docs[i] if i < len(docs) else None
        markdown = doc.markdown if doc and doc.ok else ""
        date = _dates(doc, item.published)
        title = _short(item.title or (doc.title if doc and doc.ok else "") or "Untitled", 160)
        head = f"[{i + 1}] {title}{date} · {_method(doc)}\n{_line(item.url)}"
        doc_title = doc.title if doc and doc.ok else ""
        heading = markdown.partition("\n")[0].lstrip("# ") if markdown.startswith("#") else ""
        subject = " ".join(dict.fromkeys(filter(None, (title, doc_title, heading))))
        result.append(
            Source(
                head,
                subject,
                _page(markdown, limit),
                _line(item.snippet),
                len(markdown.split()),
                bool(doc and doc.ok),
                bool(doc and doc.ok and doc.tier == "adapter"),
            )
        )
    return result


def _reason(doc: Document) -> str:
    kind = _short(doc.block.kind, 28) if doc.block else ""
    if doc.status == "error" and (
        kind == "timeout"
        or any(w in (doc.error or "").lower() for w in ("timeout", "timed out", "deadline"))
    ):
        return "timeout"
    detail = kind or (f"HTTP {doc.http_status}" if doc.http_status else "")
    return f"{doc.status} ({detail})" if detail and detail != doc.status else doc.status


def receipt(response: SearchResponse, docs: Sequence[Document]) -> str:
    total = len(response.results)
    read = sum(doc.ok for doc in docs)
    groups: dict[str, list[str]] = defaultdict(list)
    for i, doc in enumerate(docs, 1):
        if not doc.ok:
            try:
                host = urlsplit(response.results[i - 1].url).hostname
            except ValueError:
                host = None
            label = f"[{i}]" + (" " + _short(host, 26) if host else "")
            groups[_reason(doc)].append(label)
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
