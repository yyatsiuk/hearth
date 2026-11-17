"""Read the candidate pages through hearth so a judge can grade them.

    python -m evals.ranking.fetch_pages --max-index 30 [--hearth PATH] [--workers 4]

Pages are read with the paid fallback refused. A page hearth cannot read is stored with its
status; for an agent using hearth that result is a dead end, and the judge counts it so.
Output: <home>/ranking/pages/<key>.json per URL. Re-running skips pages already stored.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

from evals.ranking.pool import (
    HOME,
    graded,
    index_of,
    load_pool,
    page_path,
    settled,
    volume_failure,
)

KEEP_CHARS = 60_000
RETRY_GAP_S = 5.0


def fetch(hearth: str, url: str) -> dict[str, object] | None:
    """One page as hearth read it, or None when the daemon was too busy to take the request."""
    started = time.perf_counter()
    document = None
    for wait in (0, 3, 8, 20):
        time.sleep(wait)
        try:
            done = subprocess.run(
                [hearth, "scrape", url, "--json", "--no-fallback"],
                capture_output=True,
                text=True,
                timeout=150,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return {"url": url, "status": "error", "error": "client timeout", "markdown": ""}
        try:
            document = json.loads(done.stdout)
            break
        except ValueError:
            # No document came back: the daemon refused the connection ("listener is busy").
            continue
    if document is None:
        return None
    diagnostics = document.get("diagnostics") or {}
    return {
        "url": url,
        "final_url": document.get("final_url"),
        "status": document.get("status"),
        "http_status": document.get("http_status"),
        "title": document.get("title"),
        "tier": document.get("tier"),
        "content_type": document.get("content_type"),
        "block": document.get("block"),
        "error": document.get("error"),
        "warnings": diagnostics.get("warnings") or [],
        "words": (document.get("stats") or {}).get("words"),
        "markdown": (document.get("markdown") or "")[:KEEP_CHARS],
        "ms": round((time.perf_counter() - started) * 1000),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--max-index", type=int, default=30, help="queries numbered up to this")
    parser.add_argument("--min-index", type=int, default=0, help="queries numbered from this")
    parser.add_argument(
        "--limit",
        type=int,
        default=0,
        help="read at most this many new pages, then stop; a chain of short runs can pause "
        "between them when the machine is needed for something else",
    )
    parser.add_argument("--hearth", default="hearth")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument(
        "--retry-unknown",
        action="store_true",
        help="read again the pages that failed only because of the eval's volume (quota, 429, "
        "timeout), however often they were tried; for a quiet machine or the day after",
    )
    parser.add_argument(
        "--reverse",
        action="store_true",
        help="start from the last query; a second run started this way meets the first in the middle",
    )
    args = parser.parse_args()
    (HOME / "pages").mkdir(parents=True, exist_ok=True)
    urls: dict[str, None] = {}
    again: dict[str, None] = {}
    # Query by query, so whole pools finish early and judging can start before the run ends.
    # The daemon paces each host itself.
    paths = sorted(
        (HOME / "candidates").glob("*.json"),
        key=lambda p: (index_of(p.stem), p.stem),
        reverse=args.reverse,
    )
    for path in paths:
        if not args.min_index <= index_of(path.stem) <= args.max_index:
            continue
        for candidate in load_pool(path, plain_fallback=True).candidates:
            if not graded(path.stem, candidate.url):
                continue
            stored = page_path(candidate.url)
            if not stored.exists():
                urls[candidate.url] = None
            else:
                page = json.loads(stored.read_text())
                if not settled(page) or (args.retry_unknown and volume_failure(page)):
                    again[candidate.url] = None
    print(f"{len(urls)} pages to read, {len(again)} to read again", flush=True)
    if args.limit and len(urls) > args.limit:
        urls = dict.fromkeys(list(urls)[: args.limit])
        again = {}  # retries wait for the run that has no new page left
        print(f"reading the first {args.limit} of them in this run", flush=True)

    def work(url: str, *, first: bool = False) -> str:
        stored = page_path(url)
        if first and stored.exists():
            return "read by another run"
        before = json.loads(stored.read_text()).get("attempts", 1) if stored.exists() else 0
        page = fetch(args.hearth, url)
        if page is None:
            return "daemon busy, not stored"
        stored.write_text(json.dumps({**page, "attempts": before + 1}, ensure_ascii=False))
        return str(page["status"])

    counts: dict[str, int] = defaultdict(int)
    with ThreadPoolExecutor(args.workers) as pool:
        for number, status in enumerate(pool.map(lambda url: work(url, first=True), list(urls)), 1):
            counts[status] += 1
            if number % 50 == 0:
                print(f"{number}/{len(urls)} {dict(counts)}", flush=True)
    # Retries go one at a time with a gap per host: most of them failed because a site
    # (arXiv, GitHub) was asked too often, or because the machine was saturated.
    last: dict[str, float] = {}
    retried: dict[str, int] = defaultdict(int)
    for number, url in enumerate((u for u in again if u not in urls), 1):
        host = urlsplit(url).hostname or ""
        wait = RETRY_GAP_S - (time.monotonic() - last.get(host, float("-inf")))
        if wait > 0:
            time.sleep(wait)
        retried[work(url)] += 1
        last[host] = time.monotonic()
        if number % 25 == 0:
            print(f"again {number}/{len(again)} {dict(retried)}", flush=True)
    print("read again", dict(retried), flush=True)
    print("finished", dict(counts), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
