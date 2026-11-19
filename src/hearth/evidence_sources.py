"""Citable search sources and the compact reading receipt around their evidence."""

import hashlib
import re
from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from itertools import batched
from urllib.parse import urlsplit

from hearth.document_output import _line, _source
from hearth.models import Document, SearchResponse
from hearth.passage_blocks import Block, Heading, blocks
from hearth.passage_ranking import Candidate, Terms, rank_collection
from hearth.search_output import _health


def _short(text: str, size: int) -> str:
    text = _line(text)
    return text if len(text) <= size else text[: size - 1] + "…"


def _method(doc: Document | None) -> str:
    if not doc or not doc.ok:
        return "snippet only"
    method = _source(doc)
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


def _page(markdown: str, limit: int) -> tuple[Block, ...]:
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


def sources(response: SearchResponse, docs: Sequence[Document], limit: int) -> list[Source]:
    result = []
    for i, item in enumerate(response.results):
        doc = docs[i] if i < len(docs) else None
        markdown = doc.markdown if doc and doc.ok else ""
        date = " · " + _short(item.published, 40) if item.published else ""
        title = _short(item.title or (doc.title if doc and doc.ok else "") or "Untitled", 160)
        head = f"[{i + 1}] {title}{date} · {_method(doc)}\n{_line(item.url)}"
        result.append(
            Source(head, title, _page(markdown, limit), _line(item.snippet), len(markdown.split()))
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


@dataclass(frozen=True, slots=True)
class Offer(Candidate):
    source: int
    snippet: bool
    hits: Sequence[Terms]


def _field(text: str) -> tuple[Block, ...]:
    return (Block(text, "prose", 0, 0, len(text.split()), (), source=text),) if text else ()


_MONTH = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?"
    r"|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)
_DATE = re.compile(
    rf"\b(?:{_MONTH}\.? (?:\d{{4}}|\d{{1,2}})|\d{{1,2}} {_MONTH}|\d{{4}}-\d{{2}}-\d{{2}})\b", re.I
)


_DATE_REQUEST = re.compile(
    r"\bwhen\b|\b(?:what|which)\s+(?:(?:was|is)\s+the\s+)?(?:exact\s+)?"
    r"(?:date|month|day|year)\b(?:[,\s]+(?:and\s+)?(?:month|day|year)\b)*",
    re.I,
)


def _answer_signal(asked: str, wants_date: bool, text: str) -> float:
    # An engine sometimes quotes the question verbatim with no answer after it.
    visible = _words(text)
    _, echo, tail = visible.rpartition(asked) if asked else ("", "", "")
    if echo and (not tail or (len(tail.split()) <= 2 and re.search(r'\?["}\]]', text))):
        return 0.15
    if wants_date and _DATE.search(text):
        return 1.5
    return 1.0


def _words(text: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", text.casefold()))


def offers(
    items: Sequence[Source], question: str, limit: int
) -> tuple[list[Offer], dict[str, float]]:
    texts = [(s.page, _field(s.snippet), _field(s.title)) for s in items]
    # "Month, day and year" describes the answer format; it also matches unrelated timelines.
    date_request = _DATE_REQUEST.search(question)
    query = _DATE_REQUEST.sub(" ", question, count=1) if date_request else question
    query = re.sub(r"(?i)\b(?:was|were|been|has|have|had)\b", " ", query)
    ranked = rank_collection([field for row in texts for field in row], query, limit)
    weights = {term: w for _, ev in ranked for term, w in ev.weights.items()}
    asked = _words(question)
    wants_date = bool(date_request)
    choices = []
    for i, (page, snippet, title) in enumerate(batched(ranked, 3)):
        subject = title[1].body[0] if title[1].body else frozenset()
        for field, ranking in enumerate((page, snippet)):
            candidates, evidence = ranking
            parts = texts[i][field]
            if not parts:
                continue
            # A title can anchor an implicit engine quote or a one-paragraph date answer.
            implicit = not candidates
            if implicit and (
                field or (len(parts) == 1 and wants_date and _DATE.search(parts[0].text))
            ):
                candidates, evidence = title
            for c in candidates:
                passage = " ".join(parts[k].text for k in c.unit.indices)
                context = sum(weights[t] for t in sorted(subject.difference(c.terms)))
                score = (c.score + 0.5 * min(c.weight, context)) * _answer_signal(
                    asked, wants_date, passage
                )
                # Keep section identity local to a source when the shared selector tracks novelty.
                section = (c.section * len(items) + i) * 2 + field
                choices.append(
                    Offer(
                        c.unit,
                        section,
                        c.terms,
                        c.weight,
                        score * 0.5 if implicit else score,
                        c.start,
                        i,
                        bool(field),
                        evidence.body,
                    )
                )
    return sorted(choices, key=lambda c: -c.score), weights
