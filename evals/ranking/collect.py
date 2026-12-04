"""Collect the candidate list of every query: one ranked list per engine.

    python -m evals.ranking.collect --queries evals/ranking/queries.jsonl [more.jsonl ...]

Each engine is asked on its own, so the per-engine rank of every result is known and any
fusion can be computed later from the same lists. One merged request would cost the engines
the same number of calls, but SearXNG's JSON does not say which position came from which
engine. Output: one JSON file per query under <home>/ranking/candidates.

Every engine has its own pace and its own cooldown. Measured on 2026-11-16: at one request
per ten seconds, yandex and naver began to time out after about twenty requests and were
suspended by SearXNG. A failed engine is left alone for a growing cooldown and its query is
retried later, so one slow engine does not hold back the others. Re-running resumes.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from itertools import zip_longest
from pathlib import Path

DUCKDUCKGO = "duckduckgo web"
# SearXNG's DuckDuckGo engine fails ("parsing error", a KeyError on "results") on every
# query that uses search syntax: a quoted phrase or a `word:` form such as `site:` or
# `RuntimeError:`. Measured 2026-11-17: none of 75 quoted queries was answered while every
# one of its answers was to a plain query; in direct tests the same words were answered
# without the quotes, and without the colon, seconds after failing with them. An earlier
# note here blamed throttling; the failures began where the quoted queries begin.
# This name asks the same engine for the plain words of such a query, so the eval can say
# what that fallback is worth.
DUCKDUCKGO_PLAIN = "duckduckgo plain"
_SYNTAX = re.compile(r'"|\w:')
_OPERATOR = re.compile(r"\b(?:site|inurl|intitle|filetype|ext):", re.IGNORECASE)
# Seconds between two requests to the same engine. The two DuckDuckGo names share one
# site, so together they send one request every ten seconds.
PACE = {
    "yahoo": 8.0,
    DUCKDUCKGO: 20.0,
    DUCKDUCKGO_PLAIN: 20.0,
    "swisscows": 12.0,
    "yandex": 20.0,
    "naver": 20.0,
}
COOLDOWN_S = 90.0
MAX_COOLDOWN_S = 900.0
GIVE_UP_AFTER = 8  # failures in a row
HOME = Path(os.environ.get("HEARTH_HOME", Path.home() / ".hearth")) / "ranking"


def plain(query: str) -> str:
    """The words of a query with the search syntax taken out."""
    text = _OPERATOR.sub(" ", query).replace('"', " ").replace(":", " ")
    return " ".join(text.split())


def sent(engine: str, query: str) -> tuple[str, str]:
    """The engine and query that actually go to SearXNG for one of our engine names."""
    if engine == DUCKDUCKGO_PLAIN:
        return DUCKDUCKGO, plain(query)
    return engine, query


def wanted(engine: str, query: str) -> bool:
    """Whether this engine name is asked for this query at all."""
    syntax = bool(_SYNTAX.search(query))
    if engine == DUCKDUCKGO:
        return not syntax
    if engine == DUCKDUCKGO_PLAIN:
        return syntax
    return True


def ask(base: str, query: str, name: str) -> tuple[list[dict[str, object]], str | None]:
    engine, query = sent(name, query)
    params = urllib.parse.urlencode({"q": query, "format": "json", "engines": engine})
    request = urllib.request.Request(
        f"{base}/search?{params}", headers={"X-Forwarded-For": "127.0.0.1"}
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = json.load(response)
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        return [], type(exc).__name__
    failed = dict(tuple(item) for item in payload.get("unresponsive_engines", []))
    results = [
        {
            "url": item["url"],
            "title": item.get("title") or "",
            "snippet": item.get("content") or "",
            "published": item.get("publishedDate"),
        }
        for item in payload.get("results", [])
        if item.get("url")
    ]
    return results, failed.get(engine)


def load(path: Path, row: dict[str, str]) -> dict[str, object]:
    return json.loads(path.read_text()) if path.exists() else {**row, "engines": {}}


def store(path: Path, row: dict[str, str], engine: str, results: list[dict[str, object]]) -> None:
    record = load(path, row)
    engines = record["engines"]
    assert isinstance(engines, dict)
    engines[engine] = {
        "results": results,
        "error": None,
        "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    path.write_text(json.dumps(record, ensure_ascii=False, indent=1))


def store_given_up(path: Path, row: dict[str, str], engine: str) -> None:
    """Record that the engine was asked and never answered. An absent entry means the
    engine has not been asked yet; the next run asks again for every stored error."""
    record = load(path, row)
    engines = record["engines"]
    assert isinstance(engines, dict)
    engines[engine] = {
        "results": [],
        "error": "gave up",
        "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    path.write_text(json.dumps(record, ensure_ascii=False, indent=1))


def pending_for(engine: str, rows: list[dict[str, str]], out: Path) -> deque[dict[str, str]]:
    todo: deque[dict[str, str]] = deque()
    for row in rows:
        if not wanted(engine, row["q"]):
            continue
        engines = load(out / f"{row['id']}.json", row)["engines"]
        assert isinstance(engines, dict)
        entry = engines.get(engine)
        if not entry or entry["error"]:
            todo.append(row)
    return todo


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--queries", nargs="+", type=Path, required=True)
    parser.add_argument("--url", default="http://127.0.0.1:8081")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument(
        "--hold",
        action="append",
        default=[],
        metavar="ENGINE=SECONDS",
        help="leave an engine alone for this long first, e.g. after it blocked an earlier run",
    )
    args = parser.parse_args()
    out = HOME / "candidates"
    out.mkdir(parents=True, exist_ok=True)
    sets = [[json.loads(line) for line in path.read_text().splitlines()] for path in args.queries]
    # Interleave the sets so a partial run is balanced across them.
    rows = [row for group in zip_longest(*sets) for row in group if row][: args.limit or None]
    todo = {engine: pending_for(engine, rows, out) for engine in PACE}
    next_at = dict.fromkeys(PACE, 0.0)
    for item in args.hold:
        engine, _, seconds = item.partition("=")
        next_at[engine] = time.monotonic() + float(seconds)
    failures = dict.fromkeys(PACE, 0)
    done = dict.fromkeys(PACE, 0)
    while any(todo.values()):
        now = time.monotonic()
        ready = [e for e in PACE if todo[e] and now >= next_at[e]]
        if not ready:
            time.sleep(0.5)
            continue
        for engine in ready:
            row = todo[engine].popleft()
            results, error = ask(args.url, row["q"], engine)
            if error:
                failures[engine] += 1
                todo[engine].append(row)
                wait = min(COOLDOWN_S * 2 ** (failures[engine] - 1), MAX_COOLDOWN_S)
                next_at[engine] = time.monotonic() + wait
                print(f"{engine}: {error}; cooling down {wait:.0f}s", flush=True)
                if failures[engine] >= GIVE_UP_AFTER:
                    print(f"{engine}: giving up with {len(todo[engine])} queries left", flush=True)
                    for left in todo[engine]:
                        store_given_up(out / f"{left['id']}.json", left, engine)
                    todo[engine].clear()
                continue
            failures[engine] = 0
            done[engine] += 1
            store(out / f"{row['id']}.json", row, engine, results)
            next_at[engine] = time.monotonic() + PACE[engine]
            if done[engine] % 20 == 0:
                remaining = {e: len(q) for e, q in todo.items()}
                print(f"{engine}: {done[engine]} done; left {remaining}", flush=True)
    print("finished", done, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
