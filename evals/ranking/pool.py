"""The candidate pool of one query and the label-free ways to order it. Pure functions."""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit

from hearth.policy.gate import normalize_url

DUCKDUCKGO = "duckduckgo web"
DUCKDUCKGO_PLAIN = "duckduckgo plain"  # see collect.py
ENGINE_ORDER = ("yahoo", DUCKDUCKGO, "swisscows", "yandex", "naver")
HOME = Path(os.environ.get("HEARTH_HOME", Path.home() / ".hearth")) / "ranking"


def page_path(url: str) -> Path:
    return HOME / "pages" / f"{hashlib.sha1(url.encode()).hexdigest()[:20]}.json"


def index_of(query_id: str) -> int:
    return int(query_id.rsplit("-", 1)[1])


# One private query in three is the test set of the shipped model: never trained on and
# never used to choose a setting. The line is drawn by the query's ID alone, so collecting
# more queries later moves none across it. Public queries are always training data.
_HOLDOUT_SALT = "hearth-ranker-holdout-1"
HOLDOUT_ONE_IN = 3


def held_out(query_id: str) -> bool:
    if query_id.startswith("pub"):
        return False
    digest = hashlib.sha256(f"{_HOLDOUT_SALT}:{query_id}".encode()).digest()
    return int.from_bytes(digest[:4], "big") % HOLDOUT_ONE_IN == 0


# Private training queries numbered from here were collected for volume: one result in two
# is read and graded. On the held-out queries a model trained with 20 random results of
# about 41 graded per query scored no worse than one trained with all of them (2026-11-17,
# nDCG@10: nothing read +0.010 [+0.002, +0.018], first ten read +0.004 [-0.005, +0.012]).
# Held-out queries keep every result: they are scored, and a score needs the whole pool.
SAMPLED_FROM = 301
_SAMPLE_SALT = "hearth-ranker-sample-1"


def graded(query_id: str, url: str) -> bool:
    """Whether this result of this query is read and graded.

    Decided result by result, so an engine list that arrives later changes nothing that
    was already decided.
    """
    if query_id.startswith("pub") or index_of(query_id) < SAMPLED_FROM or held_out(query_id):
        return True
    digest = hashlib.sha256(f"{_SAMPLE_SALT}:{query_id}:{url}".encode()).digest()
    return digest[0] % 2 == 0


MAX_ATTEMPTS = 3
_TRANSIENT_ERRORS = ("timeout", "network")
_TRANSIENT_BLOCKS = ("http_429", "rate_limited")


def transient(page: dict[str, object]) -> bool:
    """A failure that says more about the moment than the page: worth reading again.

    Measured on the pilot: 25 of the 35 unreadable top-5 results were timeouts, network
    errors or rate limits caused by reading thousands of pages at once.
    """
    block = page.get("block")
    kind = block.get("kind") if isinstance(block, dict) else None
    if page.get("status") == "error":
        return kind in _TRANSIENT_ERRORS or "timeout" in str(page.get("error")).lower()
    return page.get("status") == "blocked" and kind in _TRANSIENT_BLOCKS


def settled(page: dict[str, object]) -> bool:
    """True once a page's stored result can be trusted as its real outcome."""
    attempts = page.get("attempts")
    return not transient(page) or (isinstance(attempts, int) and attempts >= MAX_ATTEMPTS)


# hearth can answer a blocked or gone page from an archived or an open copy, and says so in
# a warning. For this eval the page is what it was itself: every query read before that
# route existed has such a page as dead, and the queries can only be compared under one
# rule. Counting copies as readable is a later, deliberate step: read the dead pages of
# every query again with the route on, then grade them.
_COPY_WARNINGS = frozenset({"archived_copy", "open_copy"})


def is_copy(page: dict[str, object]) -> bool:
    warnings = page.get("warnings")
    return isinstance(warnings, list) and bool(_COPY_WARNINGS.intersection(warnings))


def volume_failure(page: dict[str, object]) -> bool:
    """A failure caused by how many pages this eval reads, not by the page itself.

    Stack Exchange allows an anonymous client 300 API calls a day, arXiv and GitHub answer
    429 to a burst, and a loaded machine times out. A person running one search meets none
    of these, so such a page is unknown, not dead: it is left out of the pools instead of
    being graded 0. Measured on the pilot: 48 of 275 "unreadable" pages were of this kind.
    """
    block = page.get("block")
    kind = block.get("kind") if isinstance(block, dict) else None
    error = str(page.get("error") or "")
    if page.get("status") == "blocked":
        return kind in _TRANSIENT_BLOCKS
    if page.get("status") != "error":
        return False
    return error.startswith("Adapter ") or error == "timeout"


@dataclass(frozen=True)
class Candidate:
    url: str
    title: str
    snippet: str
    published: str | None
    positions: tuple[tuple[str, int], ...]  # (engine, 1-based rank in that engine's list)

    @property
    def best_position(self) -> int:
        return min(position for _, position in self.positions)


@dataclass(frozen=True)
class Pool:
    id: str
    category: str
    query: str
    candidates: tuple[Candidate, ...]
    failed_engines: tuple[str, ...]


def load_pool(path: Path, *, plain_fallback: bool = False) -> Pool:
    """Merge the engine lists of one query.

    `plain_fallback` lets the list DuckDuckGo gave for the plain words of the query stand
    in where DuckDuckGo failed on the query as written. hearth does not do that today, so
    the default pool leaves it out.
    """
    record = json.loads(path.read_text())
    merged: dict[str, Candidate] = {}
    failed = []
    for engine in ENGINE_ORDER:
        entry = record["engines"].get(engine) or {"results": [], "error": "missing"}
        stand_in = record["engines"].get(DUCKDUCKGO_PLAIN)
        if plain_fallback and engine == DUCKDUCKGO and entry["error"] and stand_in:
            entry = stand_in
        if entry["error"]:
            failed.append(engine)
        seen: set[str] = set()
        for rank, item in enumerate(entry["results"], 1):
            try:
                url = normalize_url(item["url"])
            except (ValueError, UnicodeError):
                continue
            if url in seen:  # an engine listing one page twice counts once, at its best rank
                continue
            seen.add(url)
            previous = merged.get(url)
            if previous is None:
                merged[url] = Candidate(
                    url, item["title"], item["snippet"], item.get("published"), ((engine, rank),)
                )
                continue
            # Like SearXNG's own merge: keep the longer snippet, and a title if one was missing.
            longer = len(item["snippet"]) > len(previous.snippet)
            merged[url] = Candidate(
                url,
                previous.title or item["title"],
                item["snippet"] if longer else previous.snippet,
                previous.published or item.get("published"),
                (*previous.positions, (engine, rank)),
            )
    return Pool(
        record["id"], record.get("category", ""), record["q"], tuple(merged.values()), tuple(failed)
    )


def current_score(candidate: Candidate) -> float:
    """SearXNG's merge score, which is the order hearth returns today."""
    return len(candidate.positions) * sum(1.0 / position for _, position in candidate.positions)


def rrf_score(candidate: Candidate, k: int = 60) -> float:
    return sum(1.0 / (k + position) for _, position in candidate.positions)


def ordered(pool: Pool, scores: list[float]) -> list[tuple[Candidate, float]]:
    """Highest score first; ties go to the better engine rank, then the engine list order."""

    def key(pair: tuple[Candidate, float]) -> tuple[float, int, int, str]:
        candidate, score = pair
        first_engine = min(ENGINE_ORDER.index(engine) for engine, _ in candidate.positions)
        return (-score, candidate.best_position, first_engine, candidate.url)

    return sorted(zip(pool.candidates, scores, strict=True), key=key)


def url_words(url: str) -> str:
    parts = urlsplit(url)
    host = (parts.hostname or "").removeprefix("www.")
    path = re.sub(r"[-_/+.]+", " ", unquote(parts.path)).strip()
    return f"{host} {path}".strip()


def text_of(candidate: Candidate, style: str) -> str:
    if style == "ts":
        return f"{candidate.title}\n{candidate.snippet}".strip()
    if style == "tus":
        return f"{candidate.title}\n{url_words(candidate.url)}\n{candidate.snippet}".strip()
    raise ValueError(f"unknown text style {style!r}")
