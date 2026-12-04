"""Multilingual search check: are the first six results about the question, in any script?

    HEARTH_HOME=$(mktemp -d) uv run python evals/tools/multilingual_search.py \
        [--hearth PATH] [--only ID] [--lang] [--save FILE]

Each case in evals/search/multilingual.yaml is one generic question with two or three forms
of its subject. A result is on-topic when its title, snippet or address (decoded) contains
one of them, ignoring case and accents. Per query this prints how many of the first six
results are on-topic, the engine that listed each off-topic one, and the engines that were
not ok. It runs live through `hearth search --json` (one search per case, 5 s apart, the
daemon of the HEARTH_HOME it runs under, stopped at the end) and is not a unit test.
`--lang` also passes each case's language code to `hearth search --lang`. Use `--first 10`
for a top-ten comparison or `--engine-report JOURNAL` for an offline per-engine CSV.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import statistics
import subprocess
import sys
import time
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

import yaml

if __package__:
    from .search_eval import first_hit  # type: ignore[import-not-found]  # mypy checks this file as a top-level module, where no package exists
else:  # python evals/tools/multilingual_search.py
    from search_eval import first_hit

FIRST = 6
SPACING_S = 5.0


def fold(text: str) -> str:
    """Case and accents removed, so "Crème" and "creme" compare equal."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def address(url: str) -> str:
    parts = urlsplit(url)
    host = parts.hostname or ""
    try:
        host = host.encode("ascii").decode("idna")
    except UnicodeError:
        pass
    return f"{host} {unquote(parts.path)} {unquote(parts.query)}"


def on_topic(result: dict[str, Any], words: list[str]) -> bool:
    snippet = result.get("snippet", result.get("content", ""))
    text = fold(f"{result.get('title', '')} {snippet} {address(result['url'])}")
    return any(fold(word) in text for word in words)


def known_rank(case: dict[str, Any], rows: list[dict[str, Any]]) -> int | None:
    """Require a subject match on the expected host, retaining its original rank."""
    return next(
        (
            rank
            for rank, row in enumerate(rows, 1)
            if first_hit([row["url"]], case["expect"], root_ok=case.get("root_ok", False))
            and on_topic(row, case["words"])
        ),
        None,
    )


def search(
    hearth: str, case: dict[str, Any], with_lang: bool, first: int = FIRST
) -> dict[str, Any]:
    command = [hearth, "search", case["query"], "-n", str(first), "--json"]
    if with_lang:
        command += ["--lang", case["lang"]]
    out = subprocess.run(command, capture_output=True, text=True, check=False, timeout=120)
    if not out.stdout.strip():
        return {"results": [], "engines": [], "warnings": [out.stderr.strip()[-300:]]}
    response: dict[str, Any] = json.loads(out.stdout)
    return response


def report(case: dict[str, Any], response: dict[str, Any], first: int = FIRST) -> tuple[int, int]:
    results = response.get("results", [])[:first]
    off = [
        f"#{place} {'+'.join(result.get('engines', [])) or '?'}"
        for place, result in enumerate(results, 1)
        if not on_topic(result, case["words"])
    ]
    hits = len(results) - len(off)
    rank = ""
    if case.get("expect"):
        place = known_rank(case, results)
        rank = f" | known item: {place or 'miss'}"
    unhealthy = [
        f"{engine['name']}: {'' if engine.get('ok') else 'failed, '}{engine.get('reason') or ''}"
        for engine in response.get("engines", [])
        if not engine.get("ok") or engine.get("reason")
    ]
    health = "; ".join(unhealthy) or ("all ok" if response.get("engines") else "no engine report")
    warnings = " | ".join(response.get("warnings", ()))
    print(
        f"{case['id']:18s} {case['lang']:3s} {hits}/{len(results)} on-topic"
        f"{rank} | off-topic: {', '.join(off) or '-'}"
        f" | engines: {health}" + (f" | {warnings}" if warnings else ""),
        flush=True,
    )
    return hits, len(results)


def engine_report(
    cases: list[dict[str, Any]], observations: Path, first: int | None = None
) -> None:
    """Score each engine's own order, before SearXNG or hearth merges duplicates.

    Input JSONL: one object per query with id and an answers map. Each engine has
    rows (SearXNG results), time (seconds or null), and error (reason or null).
    Missing observations do not count as empty answers or as zero latency.
    """
    by_id = {c["id"]: c for c in cases}
    groups: dict[tuple[str, str], list[tuple[dict[str, Any], dict[str, Any]]]] = defaultdict(list)
    seen: set[tuple[str, str]] = set()
    with observations.open() as source:
        for line in source:
            row = json.loads(line)
            if not (case := by_id.get(row["id"])):
                continue
            for engine, answer in row.get("answers", {}).items():
                key = (row["id"], engine)
                if key in seen:
                    raise ValueError(f"Duplicate observation {key}")
                seen.add(key)
                groups[engine, case["lang"]].append((case, answer))

    out = csv.writer(sys.stdout, lineterminator="\n")
    out.writerow(
        (
            "engine",
            "language",
            "queries",
            "returned",
            "on_topic",
            "share",
            "known_ranks",
            "timed",
            "median_s",
            "p95_s",
            "errors",
        )
    )
    for (engine, lang), entries in sorted(groups.items()):
        shown = hits = 0
        times = []
        ranks = []
        failures: Counter[str] = Counter()
        for case, answer in entries:
            rows = answer["rows"][:first]
            shown += len(rows)
            hits += sum(on_topic(r, case["words"]) for r in rows)
            if case.get("expect"):
                rank = known_rank(case, rows)
                ranks.append(f"{case['id']}={rank or 'miss'}")
            if answer["time"] is not None:
                times.append(answer["time"])
            if answer["error"]:
                failures[answer["error"]] += 1
        times.sort()
        out.writerow(
            (
                engine,
                lang,
                len(entries),
                shown,
                hits,
                f"{hits / shown:.3f}" if shown else "",
                " ".join(ranks),
                len(times),
                f"{statistics.median(times):.3f}" if times else "",
                f"{times[math.ceil(0.95 * len(times)) - 1]:.3f}" if times else "",
                json.dumps(failures, sort_keys=True),
            )
        )


def main() -> int:
    parser = argparse.ArgumentParser(description="Multilingual search check.")
    parser.add_argument("--hearth", default="hearth", help="the hearth command to run")
    parser.add_argument(
        "--cases", type=Path, default=Path(__file__).parents[1] / "search" / "multilingual.yaml"
    )
    parser.add_argument("--only", action="append", help="case id (repeatable)")
    parser.add_argument("--lang", action="store_true", help="pass each case's language code")
    parser.add_argument("--save", type=Path, help="write every response here as JSON")
    parser.add_argument(
        "--first", type=int, help="positions to score (live: six; engine report: all)"
    )
    parser.add_argument(
        "--engine-report", type=Path, help="score per-engine observations offline as CSV"
    )
    args = parser.parse_args()

    cases = yaml.safe_load(args.cases.read_text(encoding="utf-8"))
    cases = [c for c in cases if not args.only or c["id"] in args.only]
    if args.first is not None and not 1 <= args.first <= 50:
        parser.error("--first must be between 1 and 50")
    if args.engine_report:
        engine_report(cases, args.engine_report, args.first)
        return 0
    first = args.first or FIRST
    saved: dict[str, Any] = {}
    hits = shown = 0
    try:
        for index, case in enumerate(cases):
            if index:
                time.sleep(SPACING_S)
            response = search(args.hearth, case, args.lang, first)
            saved[case["id"]] = response
            got, of = report(case, response, first)
            hits, shown = hits + got, shown + of
    finally:
        subprocess.run([args.hearth, "daemon", "stop"], capture_output=True, check=False)
        if args.save:
            args.save.write_text(json.dumps(saved, ensure_ascii=False, indent=1), "utf-8")
    print(f"\n{hits} of {shown} results on-topic in the first {first} of {len(cases)} queries")
    return 0


if __name__ == "__main__":
    sys.exit(main())
