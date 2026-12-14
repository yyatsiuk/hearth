"""Benchmark 3's long-PDF reserves for full R2. The original OSTI and Supreme Court orders keep
their seeds; a reserve opens only after its original list ends (PROTOCOL-3, 2026-12-13).

OSTI records state a page count ("format": "262 p.", "Pages: 262", "[262] p." or "262"),
which matched the downloaded PDF on every record checked on 2026-12-13, so the reserve keeps
only records that already claim the very hard length. The page-count check still runs on
the file. Supreme Court slip-opinion tables carry no length, so the court reserve widens the
terms and counts each opinion's pages while it is built: the same page-count gate the draw
applies, run before the order is frozen so short opinions cost no attempts. The downloaded
files stay in the draw's cache for capture.
"""

import hashlib
import json
import random
import re
from collections.abc import Iterator
from dataclasses import asdict
from datetime import timedelta
from typing import Any
from urllib.parse import quote, urlencode

from evals.capability import capture_hard
from evals.capability.design_b3 import OSTI_LONG, SCOTUS_RESERVE
from evals.capability.freeze_b3 import InputFreeze
from evals.capability.network import PoolError, Reject
from evals.capability.overlap import key
from evals.capability.pools_index import (
    OSTI_RECORDS,
    Candidate,
    Index,
    _record_name,
    full_text_pdf,
    osti_records,
    slip_opinions,
)
from evals.capability.qualify_extreme import PDF_MIN_PAGES

# Records published from 2005: 104 of 600 records sampled from the whole frame stated 100+
# pages, 54 of them from the 1990s; from 2005 on, 7 of 9 downloaded long records passed the
# page and scan checks (2026-12-13).
OSTI_PUBLISHED_FROM = "01/01/2005"
OSTI_PAGE_ROWS = 100
OSTI_PAGES = 30
# Supreme Court terms whose slip-opinion tables the parser reads (2017 and 2020-2026; 2018 and
# 2019 list none in that shape, checked 2026-12-13). The original list is the current and last
# term. 2 of 40 opinions sampled from 2020-2025 had 100+ pages.
SCOTUS_FIRST_TERM = 2017
RESERVE_LIMIT = 1_500

_STATED_PAGES = re.compile(r"\s*(?:Pages:\s*)?\[?(\d{1,5})\]?\s*(?:p\.?|pages?)?\s*", re.I)


def stated_pages(record: dict[str, Any]) -> int | None:
    """The page count an OSTI record states, or None when it states none or a page range."""
    found = _STATED_PAGES.fullmatch(str(record.get("format") or ""))
    return int(found.group(1)) if found else None


def osti_long(index: Index, rng: random.Random, freeze: InputFreeze) -> Iterator[Candidate]:
    """Full-text OSTI technical reports from 2005 on whose record states 100+ pages."""

    def build() -> tuple[list[Candidate], dict[str, Any]]:
        params = {
            "product_type": "Technical Report",
            "has_fulltext": "true",
            "entry_date_end": (index.day - timedelta(days=1)).strftime("%m/%d/%Y"),
            "publication_date_start": OSTI_PUBLISHED_FROM,
        }

        def at(page: int, rows: int) -> str:
            query = params | {"rows": str(rows), "page": str(page)}
            return OSTI_RECORDS + "?" + urlencode(query, safe="/", quote_via=quote)

        total = index.source(at(1, 1), expect_json=True).headers.get("x-total-count", "")
        if not total.isdecimal():
            raise PoolError("OSTI index gave no record count; retry with the same seed")
        pages = -(-int(total) // OSTI_PAGE_ROWS)
        chosen = sorted(rng.sample(range(1, pages + 1), min(OSTI_PAGES, pages)))
        found: list[Candidate] = []
        for number in chosen:
            for record in osti_records(index.source(at(number, OSTI_PAGE_ROWS), expect_json=True)):
                pdfs = sorted(
                    link["href"]
                    for link in record.get("links", [])
                    if link.get("rel") == "fulltext" and link.get("href") and full_text_pdf(link)
                )
                stated = stated_pages(record)
                if pdfs and stated is not None and stated >= PDF_MIN_PAGES:
                    title, publisher, year = _record_name(record)
                    found.append(
                        Candidate(pdfs[0], "pdf", title=title, publisher=publisher, year=year)
                    )
        return found, {"query": params, "records": int(total), "pages": chosen}

    return _frozen(OSTI_LONG, index, rng, freeze, build, set())


def scotus_reserve(index: Index, rng: random.Random, freeze: InputFreeze) -> Iterator[Candidate]:
    """Slip opinions of the earlier terms, from two before the current one to 2017."""
    term = index.day.year - (index.day.month < 10)
    original = {key(c.url) for c in index.index_links("scotus")}

    def build() -> tuple[list[Candidate], dict[str, Any]]:
        terms = list(range(term - 2, SCOTUS_FIRST_TERM - 1, -1))
        opinions = [
            c
            for y in terms
            for c in slip_opinions(
                index.source(f"https://www.supremecourt.gov/opinions/slipopinion/{y % 100:02}")
            )
            if key(c.url) not in original
        ]
        counted = {c.url: _pages(index, c.url) for c in sorted(set(opinions))}
        found = [c for c in opinions if counted[c.url] >= PDF_MIN_PAGES]
        return found, {"terms": terms, "opinions": len(counted), "pages": counted}

    return _frozen(SCOTUS_RESERVE, index, rng, freeze, build, original)


def _pages(index: Index, url: str) -> int:
    """The page count of an opinion's PDF; 0 when the file is rejected as the draw would.

    A paused download stops the build, which the resumed draw repeats from the cache.
    """
    try:
        file = index.net.pdf(url, False)
        with file.open("rb") as stream:
            if stream.read(5) != b"%PDF-":
                return 0
        return capture_hard.pdf_pages(file)
    except Reject:
        return 0


def _frozen(
    name: str,
    index: Index,
    rng: random.Random,
    freeze: InputFreeze,
    build: Any,
    used: set[bytes],
) -> Iterator[Candidate]:
    """The frozen order on resume; otherwise build, dedupe, shuffle, cap and freeze it."""
    file = f"{name}.json"
    path = freeze.folder / file
    digest = freeze.record().get(file)
    if digest is not None or path.exists():
        if not path.is_file():
            raise PoolError(f"missing frozen {name}")
        body = path.read_bytes()
        if hashlib.sha256(body).hexdigest() != digest:
            raise PoolError(f"{name} digest mismatch")
        return (Candidate(**item) for item in json.loads(body)["order"])
    with index.net.observing() as fetched:
        found, frame = build()
    candidates = []
    for candidate in sorted(found):
        page = key(candidate.url)
        if page not in used:
            candidates.append(candidate)
            used.add(page)
    rng.shuffle(candidates)
    order = candidates[:RESERVE_LIMIT]
    snapshot = {
        "acquired_at": (max(fetched) if fetched else index.net.clock()).isoformat(),
        "frame": frame,
        "order": [asdict(c) for c in order],
    }
    freeze.add(file, json.dumps(snapshot, sort_keys=True).encode())
    return iter(order)
