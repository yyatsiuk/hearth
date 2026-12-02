"""Replay the checked-out listing pipeline on saved engine answers, without network access."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import statistics
from collections import defaultdict
from datetime import date
from functools import cache
from pathlib import Path
from typing import Any

import httpx
from evals.ranking import pool
from evals.ranking.content_score import content_ndcg, stored_text_key
from evals.ranking.pool import DUCKDUCKGO, DUCKDUCKGO_PLAIN, ENGINE_ORDER, held_out
from evals.ranking.score import bootstrap, ndcg, split_judgments

from hearth.models import SearchOptions
from hearth.search import EngineOutcome, SearxngClient
from hearth.search.parsing import RawResult, SearchPayload, engine_query, has_search_syntax


def outcomes(record: dict[str, Any]) -> tuple[EngineOutcome, ...]:
    """Old collections retain list order but omit SearXNG's optional positions and attribution."""
    engines = (
        {row["engine"]: row for row in record["outcomes"]}
        if "outcomes" in record
        else record["engines"]
    )
    answers = []
    for engine in record.get("requested", ENGINE_ORDER):
        name = engine
        if engine == DUCKDUCKGO and has_search_syntax(record["q"]) and DUCKDUCKGO_PLAIN in engines:
            name = DUCKDUCKGO_PLAIN
        entry = engines.get(name, {})
        if "payload" in entry:  # Exact live capture, including within-engine positions and errors.
            payload = entry["payload"]
            answers.append(
                EngineOutcome(
                    engine,
                    SearchPayload.model_validate(payload) if payload is not None else None,
                    entry.get("reason"),
                )
            )
        elif not entry or entry.get("error"):
            answers.append(EngineOutcome(engine, reason=entry.get("error") or "missing"))
        else:
            rows = tuple(
                RawResult(
                    url=r["url"],
                    title=r["title"],
                    content=r["snippet"],
                    publishedDate=r.get("published"),
                )
                for r in entry["results"]
            )
            answers.append(EngineOutcome(engine, SearchPayload(results=rows)))
    return tuple(answers)


def offline_client() -> SearxngClient:
    def offline(_: httpx.Request) -> httpx.Response:
        raise AssertionError("pool replay attempted a network request")

    return SearxngClient(transport=httpx.MockTransport(offline))


async def replay(client: SearxngClient, record: dict[str, Any]) -> list[str]:
    answers = outcomes(record)
    options = SearchOptions.model_validate(record.get("options", {}))
    if options.deep or options.scrape_top:
        raise ValueError("expected a listing-only pool")
    # Retain every position for scoring after unknown-volume reads are excluded.
    # The number of raw rows bounds the whole order before its final display cut.
    size = sum(len(o.payload.results) for o in answers if o.payload)
    options = options.model_copy(update={"max_results": max(size, options.max_results)})
    response = await client._fused_response(
        record["q"],
        engine_query(record["q"], options),
        options,
        tuple(o.engine for o in answers),
        answers,
    )
    return [r.url for r in response.results]


async def run(split: str, output: Path, engines: tuple[str, ...] = ()) -> None:
    rows = {}
    client = offline_client()
    try:
        for path in sorted((pool.HOME / "candidates").glob("*.json")):
            if not (path.stem.startswith("pub-") if split == "public" else held_out(path.stem)):
                continue
            raw = path.read_bytes()
            record = json.loads(raw)
            if engines:
                record["requested"] = engines
            urls = await replay(client, record)
            rows[path.stem] = {
                "urls": urls,
                "category": record.get("category") or split,
                "pool": hashlib.sha256(raw).hexdigest(),
                "day": date.today().isoformat(),
            }
    finally:
        await client.close()
    if not rows:
        raise SystemExit("no candidate pools selected")
    await asyncio.to_thread(output.write_text, json.dumps(rows))
    print(f"{len(rows)} pools replayed")


def compare(before: Path, after: Path, changed: Path, *, judged_only: bool = False) -> None:
    old, new = (json.loads(file.read_text()) for file in (before, after))
    if old.keys() != new.keys():
        raise SystemExit("run IDs differ")
    differences: list[dict[str, Any]] = []
    groups: dict[str, list[tuple[float, float]]] = defaultdict(list)
    content_groups: dict[str, list[tuple[float, float]]] = defaultdict(list)
    text_key = cache(stored_text_key)
    categories = sorted({a["category"] for a in old.values()})
    for qid in sorted(old):
        a, b = old[qid], new[qid]
        if (a["pool"], a["day"]) != (b["pool"], b["day"]):
            raise SystemExit("run inputs or replay dates differ")
        urls = [a["urls"], b["urls"]]
        path = pool.HOME / "judgments" / f"{qid}.json"
        grades, unknown = (
            split_judgments(json.loads(path.read_text())) if path.exists() else ({}, set())
        )
        if urls[0][:10] != urls[1][:10]:
            differences.append({"id": qid, "before": urls[0][:10], "after": urls[1][:10]})
        if not grades or (
            not judged_only
            and any(u not in grades and u not in unknown for order in urls for u in order)
        ):
            continue
        ideal = [g or 0 for g in grades.values()]
        left, right = [
            ndcg([grades[u] or 0 for u in order if u in grades], ideal, 10) for order in urls
        ]
        texts = {u: text_key(u) for u in grades}
        content_left, content_right = (content_ndcg(order, grades, texts) for order in urls)
        for category in ("overall", a["category"]):
            groups[category].append((left, right))
            content_groups[category].append((content_left, content_right))
    changed.write_text("".join(json.dumps(row) + "\n" for row in differences))
    print(f"{len(differences)} changed top tens / {len(old)} pools")
    if not groups:
        raise SystemExit("no fully judged orders")
    for label, results in (("URL nDCG@10", groups), ("Distinct-text nDCG@10", content_groups)):
        print(label)
        _print_intervals(["overall", *categories], results)


def _print_intervals(categories: list[str], groups: dict[str, list[tuple[float, float]]]) -> None:
    print("category  n  before  after  paired difference  95% bootstrap")
    for category in categories:
        pairs = groups.get(category, [])
        if not pairs:
            print(f"{category}  0  n/a")
            continue
        deltas = [b - a for a, b in pairs]
        low, high = bootstrap(deltas)
        print(
            f"{category}  {len(pairs)}  {statistics.fmean(a for a, _ in pairs):.6f}  "
            f"{statistics.fmean(b for _, b in pairs):.6f}  {statistics.fmean(deltas):+.6f}  [{low:+.6f}, {high:+.6f}]"
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    runner = modes.add_parser("run")
    runner.add_argument("--split", required=True, choices=("public", "held-out"))
    runner.add_argument("--output", required=True, type=Path)
    runner.add_argument(
        "--engines", help="comma-separated engine mix to replay from the same saved pools"
    )
    comparer = modes.add_parser("compare")
    comparer.add_argument(
        "--judged-only",
        action="store_true",
        help="also admit partially judged pools, omitting missing judgments from both orders",
    )
    for flag in ("before", "after", "changed"):
        comparer.add_argument(f"--{flag}", required=True, type=Path)
    args = parser.parse_args()
    if args.mode == "run":
        engines = tuple(e.strip() for e in args.engines.split(",")) if args.engines else ()
        if set(engines) - set(ENGINE_ORDER) or len(engines) != len(set(engines)):
            parser.error("--engines must name distinct recorded engines")
        asyncio.run(run(args.split, args.output, engines))
    else:
        compare(args.before, args.after, args.changed, judged_only=args.judged_only)


if __name__ == "__main__":
    main()
