"""Replay the official-page panel, including separately captured query forms.

python -m evals.ranking.official --pools DIR --output panel.json [--features rows.csv]

Each capture uses the exact-outcome format of ranking.replay, with SearchOptions under
"options". The original form is CASE.json. CASE-plain.json is the optional
unrestricted form of a scoped search. Only a form the checked-out search requests is included.
The replay measures ordering on the full captured lists, independent of network timing.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import math
import re
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, TypedDict
from unittest.mock import patch
from urllib.parse import urlsplit

import httpx
import yaml
from evals.ranking.pool import ENGINE_ORDER
from evals.ranking.replay import outcomes, replay

from hearth.config import SearchSettings
from hearth.models import SearchOptions
from hearth.search.backend import SearxngBackend
from hearth.search.client import SearxngClient
from hearth.search.features import listing_features, page_features
from hearth.search.forms import EngineOutcome, EngineTime
from hearth.search.fusion import EngineList, fuse
from hearth.search.output import render_search
from hearth.search.parsing import SiteFilter, engine_query
from hearth.search.ranker import model_applies, packaged_model, unasked

PANEL = Path(__file__).resolve().parents[1] / "search" / "official-first.yaml"
RANKING_CASES = {
    "of-sw-sqlite-wal-starvation",
    "of-sw-go-map-iteration-error",
    "of-sw-rust-e0382",
    "of-sw-curl-retry-all-errors",
}


class PanelEntry(TypedDict):
    rank: int | None
    urls: list[str]
    forms: list[str]
    text: str


def matches(url: str, pages: Sequence[str]) -> bool:
    parts = urlsplit(url)
    address = parts.netloc.lower().removeprefix("www.") + parts.path.rstrip("/")
    if parts.query:
        address += "?" + parts.query
    return any(
        re.fullmatch(
            re.escape(p.rstrip("/")).replace(r"\{version\}", r"[0-9]+(?:\.[0-9]+)*"), address
        )
        for p in pages
    )


class RecordedSearch(SearxngBackend):
    """Serve recorded answers for each query form requested by the client."""

    def __init__(self, forms: Sequence[dict[str, Any]]) -> None:
        def offline(_: httpx.Request) -> httpx.Response:
            raise AssertionError("panel replay attempted a network request")

        super().__init__(SearchSettings(), transport=httpx.MockTransport(offline))
        self.forms = {
            engine_query(form["q"], SearchOptions.model_validate(form["options"])): form
            for form in forms
        }
        self.inventory = tuple(forms[0].get("requested", ENGINE_ORDER))
        self.asked: list[str] = []

    async def requested(self, options: SearchOptions, disabled: tuple[str, ...]) -> tuple[str, ...]:
        """A capture taken with the default engines replays the engines it recorded."""
        if options.engines:
            return await super().requested(options, disabled)
        return self.inventory

    async def ask(
        self,
        query: str,
        options: SearchOptions,
        engines: tuple[str, ...],
        disabled: tuple[str, ...],
        on_answer: Callable[[tuple[EngineList, ...]], None] | None = None,
        *,
        deadline: float | None = None,
        engine_time: EngineTime | None = None,
        unfiltered: frozenset[str] = frozenset(),
        site_scoped: bool = False,
        site: SiteFilter | None = None,
    ) -> tuple[EngineOutcome, ...]:
        if site_scoped and query not in self.forms:
            # The host-as-a-word search is newer than the capture: answer it as unavailable.
            return tuple(EngineOutcome(engine, reason="not captured") for engine in engines)
        if query not in self.forms:
            raise ValueError(f"No capture for requested form: {query}")
        self.asked.append(query)
        answers = {o.engine: o for o in outcomes(self.forms[query])}
        return tuple(answers[engine] for engine in engines)


async def features(case: dict[str, Any], record: dict[str, Any]) -> list[dict[str, object]]:
    """Model inputs for the four diagnosed, unrestricted, listing-only searches."""
    answers = outcomes(record)
    lists = [EngineList(a.engine, a.payload.results) for a in answers if a.payload]
    failed = frozenset(
        a.engine
        for a in answers
        if not a.payload or a.engine in dict(a.payload.unresponsive_engines)
    )
    query = record["q"]
    model = packaged_model()
    if model is None:
        raise ValueError("Packaged model unavailable")
    applies = model_applies(model, record["requested"], failed)
    if applies:
        lists.sort(key=lambda item: model.engines.index(item.engine))
    pool = fuse(lists)
    rows = listing_features(
        query, pool, model.engines, failed | unasked(model, record["requested"])
    )
    evidence = page_features(query, pool, [None] * len(pool))
    inputs = [r | e for r, e in zip(rows, evidence, strict=True)]
    scores = model.score(inputs)
    full = await replay(record)
    order = {u: i for i, u in enumerate(full, 1)}
    return [
        {
            "id": case["id"],
            "official": matches(item.result.url, case["pages"]),
            "url": item.result.url,
            "display_rank": order.get(item.result.url),
            "fusion_rank": i,
            "engine_ranks": json.dumps(dict(item.ranks)),
            "model_score": score if applies else None,
            **{
                k: v if math.isfinite(v) else None
                for k, v in row.items()
                if k in model.payload.features
            },
        }
        for i, (item, score, row) in enumerate(zip(pool, scores, inputs, strict=True), 1)
    ]


async def run(cases: list[dict[str, Any]], pools: Path, output: Path, table: Path | None) -> None:
    panel: dict[str, PanelEntry] = {}
    rows = []
    for case in cases:
        label = case["id"]
        base = json.loads((pools / f"{label}.json").read_text())
        options = SearchOptions.model_validate(base["options"])
        if (case["query"], case.get("site")) != (base["q"], options.site):
            raise ValueError(f"Query or site in capture disagrees with case {label}")
        forms = [base]
        if (path := pools / f"{label}-plain.json").is_file():
            forms.append(json.loads(path.read_text()))
        backend = RecordedSearch(forms)
        client = SearxngClient(backend=backend)
        try:
            reply = await client.search(
                case["query"], options.model_copy(update={"max_results": 10})
            )
            urls = [r.url for r in reply.results]
            rank = next((i for i, url in enumerate(urls, 1) if matches(url, case["pages"])), None)
            # A fixed delimiter nonce makes the displayed text byte-comparable across replays.
            with patch("hearth.output.reply_text.secrets.token_hex", return_value="0" * 32):
                rendered = render_search(reply)
            panel[label] = {
                "rank": rank,
                "urls": urls,
                "forms": backend.asked,
                "text": rendered,
            }
            if table and label in RANKING_CASES:
                rows.extend(await features(case, base))
            print(f"{label}  rank={rank}  results={len(urls)}  forms={len(backend.asked)}")
        finally:
            await client.close()
    await asyncio.to_thread(output.write_text, json.dumps(panel, ensure_ascii=False, indent=2))
    if table and rows:
        with table.open("w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
    ranks = [r["rank"] for r in panel.values()]
    hits = [sum(r is not None and r <= k for r in ranks) for k in (1, 3, 10)]
    print(
        f"first={hits[0]}  top3={hits[1]}  top10={hits[2]}  absent={len(ranks) - hits[2]}  n={len(ranks)}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pools", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--features", type=Path, help="all feature values for the four ranking cases"
    )
    parser.add_argument("--only", action="append", help="score one case (repeatable)")
    args = parser.parse_args()
    cases = yaml.safe_load(PANEL.read_text())
    if args.only:
        missing = set(args.only) - {c["id"] for c in cases}
        if missing:
            parser.error(f"unknown case IDs: {sorted(missing)}")
        cases = [c for c in cases if c["id"] in args.only]
    asyncio.run(run(cases, args.pools, args.output, args.features))


if __name__ == "__main__":
    main()
