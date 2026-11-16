"""Known-item search eval: does the right site show up near the top?

    uv run python evals/tools/search_eval.py [--backend searxng|hearth] [--url URL]
        [--engines a,b,c] [--cjk-engines a,b,c]

`searxng` queries the backend directly, which measures the engine mix on its own. It
routes CJK queries and drops off-site results the way hearth does, so `--engines` can
compare engine mixes on one SearXNG without editing its settings. `hearth` goes through
`hearth search --json` with the live configuration. Cases are in evals/search/cases.yaml.
"""

from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import yaml

from hearth.config import SearchSettings
from hearth.models import SearchOptions
from hearth.search.parsing import on_site, routed_options


def searxng(
    base: str, query: str, site: str | None, engines: str | None, cjk_engines: str
) -> tuple[list[str], list[str]]:
    options = routed_options(query, SearchOptions(engines=engines), cjk_engines)
    params = {"q": f"site:{site} {query}" if site else query, "format": "json"}
    if options.engines:
        params["engines"] = options.engines
    response = httpx.get(
        f"{base}/search", params=params, headers={"X-Forwarded-For": "127.0.0.1"}, timeout=30
    )
    data = response.json()
    dead = [f"{name}:{reason}" for name, reason in data.get("unresponsive_engines", [])]
    urls = [item["url"] for item in data.get("results", [])]
    return [url for url in urls if not site or on_site(url, site)], dead


def hearth(query: str, site: str | None) -> tuple[list[str], list[str]]:
    command = ["hearth", "search", query, "-n", "10", "--json"]
    if site:
        command += ["--site", site]
    out = subprocess.run(command, capture_output=True, text=True, check=False, timeout=90)
    data = json.loads(out.stdout or "{}")
    dead = [e["name"] for e in data.get("engines", []) if not e.get("ok")]
    return [item["url"] for item in data.get("results", [])], dead


def on_host(url: str, suffix: str) -> bool:
    host = urlsplit(url).hostname or ""
    return host == suffix or host.endswith(suffix if suffix.startswith(".") else f".{suffix}")


def first_hit(urls: list[str], expect: list[str], *, root_ok: bool = False) -> int | None:
    """Rank of the first result on an expected host that is a page, not the bare domain.

    An engine can return a site's front page under a specific page's title; that is the
    right domain and the wrong answer, unless the front page is what the case asks for.
    """
    for rank, url in enumerate(urls, 1):
        parts = urlsplit(url)
        bare = not parts.path.strip("/") and not parts.query
        if any(on_host(url, suffix) for suffix in expect) and (root_ok or not bare):
            return rank
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Known-item search eval.")
    parser.add_argument("--backend", choices=["searxng", "hearth"], default="searxng")
    parser.add_argument("--url", default="http://127.0.0.1:8081")
    parser.add_argument("--cases", type=Path, default=Path("evals/search/cases.yaml"))
    parser.add_argument("--engines", help="searxng backend: engines for non-CJK queries")
    parser.add_argument(
        "--cjk-engines",
        default=SearchSettings().cjk_engines,
        help="searxng backend: engines for CJK queries (default: hearth's setting)",
    )
    args = parser.parse_args()

    cases = yaml.safe_load(args.cases.read_text(encoding="utf-8"))
    hits = empty = scoped_ok = scoped = 0
    seconds: list[float] = []
    for case in cases:
        started = time.monotonic()
        site = case.get("site")
        if args.backend == "searxng":
            urls, dead = searxng(args.url, case["query"], site, args.engines, args.cjk_engines)
        else:
            urls, dead = hearth(case["query"], site)
        seconds.append(time.monotonic() - started)
        within = case.get("within", 5)
        rank = first_hit(urls, case["expect"], root_ok=case.get("root_ok", False))
        hit = rank is not None and rank <= within
        hits += hit
        empty += not urls
        note = ""
        if "all_on" in case:
            scoped += 1
            clean = bool(urls) and all(on_host(url, case["all_on"]) for url in urls[:10])
            scoped_ok += clean
            note = "" if clean else " (results off-site)"
        print(
            f"{'PASS' if hit else 'FAIL'} {case['id']:26s} rank={rank!s:>4} n={len(urls):3d} "
            f"{seconds[-1]:4.1f}s dead={len(dead)}{note}",
            flush=True,
        )
        time.sleep(1.5)
    total = len(cases)
    print(
        f"\n{args.backend}: {hits}/{total} found within the cut-off ({100 * hits / total:.0f}%), "
        f"{empty} empty result sets, site filter honoured {scoped_ok}/{scoped}, "
        f"median {statistics.median(seconds):.1f}s, slowest {max(seconds):.1f}s"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
