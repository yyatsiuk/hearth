"""What the ranker knows about each result of one search. Pure functions of their input.

Two kinds of evidence. Listing evidence costs nothing: where each engine placed the page,
how its title, snippet and URL match the query, what kind of site it is. Page evidence
exists only for results hearth has read: whether the page could be read at all, and how
its text matches the query. A result that was not read has no page evidence, which the
model sees as missing values.

`evals/ranking/train.py` builds its training rows with these same functions, so the
model is always scored on features computed exactly as they were at training time.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING
from urllib.parse import unquote, urlsplit

from hearth.text.words import ascii_tokens, ascii_words, tokens

if TYPE_CHECKING:
    from hearth.search.fusion import FusedResult
    from hearth.temporal import StatedPeriod

MISSING = float("nan")
PAGE_CHARS = 60_000  # page text beyond this is not looked at
READABLE_WORDS = 25  # fewer words than this is a shell, not a page
_HEAD_CHARS = 1500
_WINDOW_CHARS = 900
# Length a page's word counts are normalised to. A fixed value, so one page's evidence does
# not depend on which other pages happened to be read.
_PAGE_TOKENS = 1500.0
_SYNTAX = re.compile(r'"|\w:')
_PHRASE = re.compile(r'"([^"]{3,})"')
# Yahoo, DuckDuckGo and Swisscows all draw on Bing's index: three listings there are
# closer to one opinion than to three, so they are counted apart from the other engines.
BING_FAMILY = ("yahoo", "duckduckgo web", "swisscows")
_SITE_KINDS = {
    "qa": ("stackoverflow.com", "stackexchange.com", "superuser.com", "serverfault.com",
           "askubuntu.com"),
    "forum": ("reddit.com", "news.ycombinator.com", "quora.com", "lobste.rs"),
    "bloghost": ("medium.com", "dev.to", "substack.com", "hashnode.dev", "wordpress.com",
                 "blogspot.com"),
    "code": ("github.com", "gitlab.com", "bitbucket.org"),
    "paper": ("arxiv.org", "openreview.net", "aclanthology.org", "acm.org", "ieee.org",
              "semanticscholar.org", "nature.com", "springer.com", "sciencedirect.com",
              "neurips.cc", "mlr.press"),
    "video": ("youtube.com", "youtu.be", "vimeo.com", "bilibili.com"),
    "social": ("x.com", "twitter.com", "linkedin.com", "facebook.com", "pinterest.com",
               "instagram.com", "tiktok.com"),
}  # fmt: skip
_DOCS_HOST = re.compile(r"^(docs?|developers?|learn|support|help|wiki)\.")
_DOCS_PATH = re.compile(r"/(docs?|documentation|reference|manual|guide)s?/")
_CODE_QUERY = re.compile(r"[_(){}\[\]<>=]|::|\w\.\w+\(|[a-z][A-Z]")
_VERSION_QUERY = re.compile(r"\b(?:v?\d+\.\d+|20[12]\d)\b")
_QUESTION = re.compile(r"(?i)(how|what|why|when|which|can|does|is)\b")
PAGE_FEATURES = (
    "pl:ok", "pl:words", "pl:cover", "pl:cover_head", "pl:window", "pl:bm25", "pl:phrase",
    "pl:title", "pl:code",
)  # fmt: skip


@dataclass(frozen=True)
class PageText:
    """A page hearth read for this search. An unreadable page has no text."""

    readable: bool
    title: str = ""
    text: str = ""
    words: int = 0
    period: StatedPeriod | None = None
    dated: StatedPeriod | None = None
    published: str | None = None


type Tokenizer = Callable[[str], list[str]]


def tokenizer(query: str) -> Tokenizer:
    """How this query, and the titles, snippets and pages it is matched with, are read.

    The model was trained on the ASCII pattern, so a query whose every word that pattern
    reads whole keeps it, documents included, and gets the features it was trained on.
    Any other query (Cyrillic, Greek, CJK, accented Latin) is read in its own script.
    """
    return ascii_tokens if ascii_words(query) else tokens


def query_terms(query: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(tokenizer(query)(query)))


def quoted_phrases(query: str) -> tuple[str, ...]:
    return tuple(p.lower() for p in _PHRASE.findall(query))


def url_words(url: str) -> str:
    parts = urlsplit(url)
    host = (parts.hostname or "").removeprefix("www.")
    path = re.sub(r"[-_/+.]+", " ", unquote(parts.path)).strip()
    return f"{host} {path}".strip()


def _covered(terms: Sequence[str], found: set[str]) -> float:
    return len(found.intersection(terms)) / max(len(terms), 1)


def _bm25(terms: Sequence[str], counts: Counter[str], length: int, stats: _Corpus) -> float:
    # Okapi BM25 with k1 = 1.2 and b = 0.75, over the results of this one search.
    total = 0.0
    for term in terms:
        tf = counts[term]
        if tf:
            df = stats.df[term]
            idf = math.log(1 + (stats.size - df + 0.5) / (df + 0.5))
            total += idf * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * length / stats.mean_length))
    return total


@dataclass(frozen=True)
class _Corpus:
    df: Counter[str]
    size: int
    mean_length: float


def _corpus(documents: Sequence[Sequence[str]]) -> _Corpus:
    df: Counter[str] = Counter()
    for document in documents:
        df.update(set(document))
    mean = sum(len(d) for d in documents) / len(documents) if documents else 0.0
    return _Corpus(df, len(documents), mean or 1.0)


def _listing_documents(fused: Sequence[FusedResult], read: Tokenizer) -> list[list[str]]:
    return [read(f"{f.result.title} {url_words(f.result.url)} {f.result.snippet}") for f in fused]


def _query_features(query: str, terms: Sequence[str], pool: int, alive: int) -> dict[str, float]:
    return {
        "q:syntax": float(_SYNTAX.search(query) is not None),
        "q:tokens": float(min(len(terms), 12)),
        "q:codey": float(_CODE_QUERY.search(query) is not None),
        "q:versioned": float(_VERSION_QUERY.search(query) is not None),
        "q:question": float(_QUESTION.match(query) is not None),
        "q:pool": float(pool),
        "q:alive": float(alive),
    }


def _engine_features(
    ranks: dict[str, int], place: int, engines: Sequence[str], failed: frozenset[str]
) -> dict[str, float]:
    alive = sum(1 for e in engines if e not in failed)
    row = {f"rr:{e}": 1.0 / ranks[e] if e in ranks else 0.0 for e in engines}
    row.update({f"fail:{e}": float(e in failed) for e in engines})
    row.update(
        {
            "n_engines": float(len(ranks)),
            "share": len(ranks) / max(alive, 1),
            "n_bing": float(sum(1 for e in ranks if e in BING_FAMILY)),
            "n_other": float(sum(1 for e in ranks if e not in BING_FAMILY)),
            # The formula hearth used before: engines that agree, times how high they put it.
            "current": len(ranks) * sum(1.0 / rank for rank in ranks.values()),
            "rrf": sum(1.0 / (60 + rank) for rank in ranks.values()),
            "best_rr": 1.0 / min(ranks.values()),
            "today_rr": 1.0 / place,
        }
    )
    return row


def host_kind(host: str, kind: str) -> bool:
    """The same known forum, Q&A or publishing platform used in search ranking."""
    return any(host == m or host.endswith("." + m) for m in _SITE_KINDS[kind])


def _site_features(url: str, terms: Sequence[str], siblings: int) -> dict[str, float]:
    parts = urlsplit(url)
    host = (parts.hostname or "").removeprefix("www.")
    labels = host.split(".")
    name = labels[-2] if len(labels) >= 2 else host
    path = parts.path
    row = {
        "host:in_query": float(any(len(t) >= 4 and (t in name or name in t) for t in terms)),
        "host:docs": float(
            _DOCS_HOST.search(host) is not None or _DOCS_PATH.search(path) is not None
        ),
        "host:pdf": float(path.lower().endswith(".pdf")),
        "host:depth": float(min(len([s for s in path.split("/") if s]), 6)),
        "host:root": float(not path.strip("/")),
        "host:siblings": float(siblings),
        "host:labels": float(min(len(labels), 5)),
        "host:public": float(host.endswith((".org", ".edu", ".gov"))),
        "url:len": min(len(url), 200) / 200,
        "url:query": float(bool(parts.query)),
    }
    for kind in _SITE_KINDS:
        row[f"host:{kind}"] = float(host_kind(host, kind))
    return row


def listing_features(
    query: str, fused: Sequence[FusedResult], engines: Sequence[str], failed: frozenset[str]
) -> tuple[dict[str, float], ...]:
    """One row per result, in the order given, which must be the formula's order.

    `engines` are the engines the model knows; `failed` those that did not answer.
    """
    read = tokenizer(query)
    terms = query_terms(query)
    phrases = quoted_phrases(query)
    documents = _listing_documents(fused, read)
    stats = _corpus(documents)
    hosts = Counter((urlsplit(f.result.url).hostname or "").removeprefix("www.") for f in fused)
    alive = sum(1 for e in engines if e not in failed)
    shared = _query_features(query, terms, len(fused), alive)
    rows = []
    for place, (item, document) in enumerate(zip(fused, documents, strict=True), start=1):
        result = item.result
        title, snippet = set(read(result.title)), set(read(result.snippet))
        address = set(read(url_words(result.url)))
        blob = f"{result.title} {result.snippet} {unquote(result.url)}".lower()
        host = (urlsplit(result.url).hostname or "").removeprefix("www.")
        row = _engine_features(dict(item.ranks), place, engines, failed)
        row.update(_site_features(result.url, terms, hosts[host]))
        row.update(shared)
        row.update(
            {
                "lex:title": _covered(terms, title),
                "lex:snippet": _covered(terms, snippet),
                "lex:url": _covered(terms, address),
                "lex:cover": _covered(terms, title | snippet | address),
                "lex:bm25": _bm25(terms, Counter(document), len(document), stats),
                "lex:phrase": sum(p in blob for p in phrases) / len(phrases) if phrases else 0.0,
                "lex:has_phrase": float(bool(phrases)),
                "snip:len": min(len(result.snippet), 400) / 400,
                "snip:dated": float(result.published is not None),
            }
        )
        rows.append(row)
    return tuple(rows)


def page_features(
    query: str, fused: Sequence[FusedResult], pages: Sequence[PageText | None]
) -> tuple[dict[str, float], ...]:
    """One row per result: how the page's own text matches the query.

    `None` is a result that was not read; every value of its row is missing. A page's row
    depends on the query, the page and the listings only, never on the other pages read:
    how rare a query word is comes from the titles and snippets of this search.
    """
    read = tokenizer(query)
    terms = query_terms(query)
    phrases = quoted_phrases(query)
    stats = replace(_corpus(_listing_documents(fused, read)), mean_length=_PAGE_TOKENS)
    return tuple(
        dict.fromkeys(PAGE_FEATURES, MISSING)
        if page is None
        else _page_row(page, terms, phrases, stats, read)
        for page in pages
    )


def _page_row(
    page: PageText, terms: Sequence[str], phrases: Sequence[str], stats: _Corpus, read: Tokenizer
) -> dict[str, float]:
    if not page.readable:
        return {**dict.fromkeys(PAGE_FEATURES, 0.0)}
    text = page.text[:PAGE_CHARS]
    low = text.lower()
    document = read(text)
    windows = [
        _covered(terms, set(read(text[start : start + _WINDOW_CHARS])))
        for start in range(0, len(text), _WINDOW_CHARS)
    ]
    return {
        "pl:ok": 1.0,
        "pl:words": math.log10(page.words + 1),
        "pl:cover": _covered(terms, set(document)),
        "pl:cover_head": _covered(terms, set(read(text[:_HEAD_CHARS]))),
        "pl:window": max(windows, default=0.0),
        "pl:bm25": _bm25(terms, Counter(document), len(document), stats),
        "pl:phrase": sum(p in low for p in phrases) / len(phrases) if phrases else 0.0,
        "pl:title": _covered(terms, set(read(page.title))),
        "pl:code": float(min(text.count("```") // 2, 10)),
    }
