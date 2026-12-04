"""Known-item search eval: does the right site show up near the top?

    uv run python evals/tools/search_eval.py [--backend searxng|hearth] [--url URL]
        [--engines a,b,c] [--cjk-engines a,b,c]

`searxng` queries the backend directly, which measures the engine mix on its own. It
routes CJK queries and drops off-site results the way hearth does, so `--engines` can
compare engine mixes on one SearXNG without editing its settings. `hearth` goes through
`hearth search --json` with the live configuration. Cases are in evals/search/cases.yaml.

On a throwaway URL, use `--engines a,b --observe JOURNAL` with scripts-tuning.yaml
to save separate engine rankings and failures. Reuse the journal across invocations to
honour pacing, blocks and the 80-request limit. Score it with multilingual_search.py.
`--record FILE` and `--replay FILE` compare the known-item control on identical responses.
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


def search_params(
    query: str, site: str | None, engines: str | None, cjk_engines: str
) -> dict[str, str]:
    options = routed_options(query, SearchOptions(engines=engines), cjk_engines)
    params = {"q": f"site:{site} {query}" if site else query, "format": "json"}
    if options.engines:
        params["engines"] = options.engines
    return params


def searxng(base: str, params: dict[str, str]) -> tuple[list[str], list[str]]:
    response = httpx.get(
        f"{base}/search", params=params, headers={"X-Forwarded-For": "127.0.0.1"}, timeout=30
    )
    response.raise_for_status()
    data = response.json()
    dead = [f"{name}:{reason}" for name, reason in data.get("unresponsive_engines", [])]
    urls = [item["url"] for item in data.get("results", [])]
    return urls, dead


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
    parser.add_argument("--only", action="append", help="case id to run (repeatable)")
    parser.add_argument("--engines", help="searxng backend: engines for non-CJK queries")
    capture = parser.add_mutually_exclusive_group()
    capture.add_argument(
        "--observe",
        type=Path,
        help="measure individual --engines in a shared JSONL journal, on an isolated --url",
    )
    capture.add_argument(
        "--record", type=Path, help="save SearXNG requests, URL order and failures"
    )
    capture.add_argument("--replay", type=Path, help="score the same recorded requests offline")
    parser.add_argument("--spacing", type=float, default=5.0, help="seconds between live searches")
    parser.add_argument(
        "--cjk-engines",
        default=SearchSettings().cjk_engines,
        help="searxng backend: engines for CJK queries (default: hearth's setting)",
    )
    args = parser.parse_args()
    if (args.record or args.replay or args.observe) and args.backend != "searxng":
        parser.error("record and replay require the searxng backend")
    if args.spacing < 0:
        parser.error("spacing must be nonnegative")
    recorded = json.loads(args.replay.read_text()) if args.replay else None
    collected = {}

    cases = yaml.safe_load(args.cases.read_text(encoding="utf-8"))
    if args.only:
        missing_ids = set(args.only) - {case["id"] for case in cases}
        if missing_ids:
            parser.error(f"unknown cases: {sorted(missing_ids)}")
        cases = [case for case in cases if case["id"] in args.only]
    if args.observe:
        target = urlsplit(args.url)
        if (
            not args.engines
            or target.hostname not in {"127.0.0.1", "::1", "localhost"}
            or target.port in {None, 8081}
        ):
            parser.error(
                "--observe requires explicit --engines and a loopback throwaway --url on another port"
            )
        if __package__:
            from .engine_measure import observe  # type: ignore[import-not-found]  # noqa: PLC0415 - mypy checks this file as a top-level module, where no package exists
        else:
            from engine_measure import observe  # noqa: PLC0415 - standalone evaluation script

        observe(args.url, cases, [e.strip() for e in args.engines.split(",")], args.observe)
        return 0
    hits = empty = scoped_ok = scoped = 0
    seconds: list[float] = []
    for case in cases:
        started = time.monotonic()
        site = case.get("site")
        if args.backend == "searxng":
            params = search_params(case["query"], site, args.engines, args.cjk_engines)
            if recorded is None:
                urls, dead = searxng(args.url, params)
                elapsed = time.monotonic() - started
            else:
                entry = recorded[case["id"]]
                if entry["params"] != params:
                    raise ValueError(f"Engine selection or query changed for {case['id']}")
                urls, dead, elapsed = entry["urls"], entry["dead"], entry["seconds"]
            if args.record:
                collected[case["id"]] = {
                    "params": params,
                    "urls": urls,
                    "dead": dead,
                    "seconds": elapsed,
                }
                args.record.write_text(json.dumps(collected, ensure_ascii=False))
            if site:
                urls = [url for url in urls if on_site(url, site)]
        else:
            urls, dead = hearth(case["query"], site)
            elapsed = time.monotonic() - started
        seconds.append(elapsed)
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
        if len(seconds) < len(cases) and recorded is None:
            time.sleep(args.spacing)
    total = len(cases)
    print(
        f"\n{args.backend}: {hits}/{total} found within the cut-off ({100 * hits / total:.0f}%), "
        f"{empty} empty result sets, site filter honoured {scoped_ok}/{scoped}, "
        f"median {statistics.median(seconds):.1f}s, slowest {max(seconds):.1f}s"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
