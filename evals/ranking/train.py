"""Train the result ranker hearth ships, and measure how much better it orders results.

    PYTHONPATH=src:. python -m evals.ranking.train                     # cross-validated report
    PYTHONPATH=src:. python -m evals.ranking.train --protocol holdout  # train on the training
                                                                       # queries, score on the
                                                                       # held-out private ones
    PYTHONPATH=src:. python -m evals.ranking.train --protocol public   # train on public queries,
                                                                       # score on every private one
    PYTHONPATH=src:. python -m evals.ranking.train --write             # train on the training
                                                                       # queries, write the model

Training rows are built by hearth's own code: the stored engine lists go through
`hearth.search.fusion.fuse` and `hearth.search.features`, so the shipped model is scored
on exactly the features it was trained on. numpy and lightgbm are needed only here;
hearth evaluates the stored trees itself (`hearth.search.trees`), and `--write` refuses to
store a model whose scores hearth does not reproduce.

The training queries are every public query (`queries.jsonl`) and two private queries in
three. The third private query (`pool.held_out`, fixed by the query's ID) is the test set:
`--protocol holdout` scores on it, and nothing is trained or chosen on it. To choose a
setting (`--trees`, `--leaves`, `--engine-dropout`, `--without ENGINE`), compare
cross-validated runs: they use the training queries only.

One model serves every search. Each training query is shown several times with a
different set of pages "read" (none, the first 5, 10 or 20 of the formula's order, all,
random subsets); a page that was not read has its page features missing. With
`--engine-dropout` each query is also shown once with one engine's list removed, as when
an engine is rate-limited.

Private queries and the pages read for them never leave the machine that owns them; only
the model's weights are committed. On a machine without private queries, every command
runs on the public ones alone.
"""

from __future__ import annotations

import argparse
import json
import random
import statistics
import sys
from collections import Counter
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

import lightgbm as lgb
import numpy as np
from evals.ranking.pool import (
    DUCKDUCKGO,
    DUCKDUCKGO_PLAIN,
    ENGINE_ORDER,
    HOME,
    graded,
    held_out,
    index_of,
    is_copy,
    page_path,
)
from evals.ranking.score import bootstrap, load_judgments, load_unknown, metrics
from evals.ranking.tree_export import export_model

from hearth.search.features import (
    PAGE_FEATURES,
    READABLE_WORDS,
    PageText,
    listing_features,
    page_features,
    query_terms,
)
from hearth.search.fusion import EngineList, FusedResult, fuse
from hearth.search.parsing import RawResult, has_search_syntax
from hearth.search.ranker import model_applies, rank
from hearth.search.trees import ModelPayload, TreeModel

MODEL_PATH = Path(__file__).resolve().parents[2] / "src" / "hearth" / "search" / "ranker.json"
DEPTHS = (5, 10, 20)
# A deep search stops waiting at its deadline. How long each page took was recorded when
# the eval read it, under the eval's own load, so these are pessimistic.
DEADLINES_S = (5, 10, 15)
# Chosen 2026-11-18 by a cross-validated search on the training queries, 67 finished trials
# (docs/DESIGN.md section 10). The settings before it were set by hand: lambdarank, 7
# leaves, learning rate 0.04.
PARAMS: dict[str, Any] = {
    "objective": "rank_xendcg", "n_estimators": 200, "learning_rate": 0.052, "num_leaves": 23,
    "min_child_samples": 37, "subsample": 0.906, "subsample_freq": 1, "colsample_bytree": 0.763,
    "reg_lambda": 5.9, "reg_alpha": 0.0015, "verbose": -1, "n_jobs": 4,
}  # fmt: skip
Scores = dict[str, dict[str, float]]  # query id -> metric -> value


@dataclass(frozen=True)
class Variant:
    """One query's results under one set of answering engines, every page read."""

    fused: tuple[FusedResult, ...]  # the graded results, in the formula's order
    labels: tuple[int, ...]
    matrix: Any  # one row per graded result, one column per feature
    # Every result the engines returned, as hearth is asked to rank them, and where each
    # graded result stands in that list.
    full: tuple[FusedResult, ...]
    place: tuple[int, ...]

    @property
    def urls(self) -> tuple[str, ...]:
        return tuple(f.result.url for f in self.fused)


@dataclass(frozen=True)
class Example:
    id: str
    query: str
    record: dict[str, Any]
    grades: dict[str, int | None]
    unknown: frozenset[str]
    failed: frozenset[str]
    base: Variant


@cache
def page_seconds(url: str) -> float:
    return float(json.loads(page_path(url).read_text()).get("ms") or 0) / 1000


@cache
def page_text(url: str) -> PageText:
    page = json.loads(page_path(url).read_text())
    if page.get("status") != "ok" or (page.get("words") or 0) < READABLE_WORDS or is_copy(page):
        return PageText(readable=False)
    return PageText(True, page.get("title") or "", page.get("markdown") or "", page["words"])


def engine_lists(
    record: dict[str, Any], engines: tuple[str, ...], drop: str | None = None
) -> tuple[list[EngineList], frozenset[str]] | None:
    """The lists hearth would fuse, or None while an engine has not been asked yet."""
    lists, failed = [], set()
    for engine in engines:
        if engine != DUCKDUCKGO and engine not in record["engines"]:
            return None  # the collector stores an entry, results or failure, once it asked
        entry = record["engines"].get(engine) or {"results": [], "error": "missing"}
        stand_in = record["engines"].get(DUCKDUCKGO_PLAIN)
        if engine == DUCKDUCKGO and entry["error"] and stand_in:
            entry = stand_in  # hearth asks DuckDuckGo for the plain words of such a query
        if engine == DUCKDUCKGO and entry["error"]:
            return None
        if entry["error"] or engine == drop:
            failed.add(engine)
            continue
        results = tuple(
            RawResult(
                url=item["url"],
                title=item["title"],
                content=item["snippet"],
                publishedDate=item.get("published"),
                engines=(engine,),
            )
            for item in entry["results"]
        )
        lists.append(EngineList(engine, results))
    return lists, frozenset(failed)


class Data:
    """Every usable query with its feature matrix, built by hearth's own feature code."""

    def __init__(
        self, engines: tuple[str, ...], max_index: int, public_only: bool, missing: float = 0.0
    ) -> None:
        self.engines = engines
        # Share of a query's results that may still be ungraded (pages waiting for another
        # read); they are left out like unknown pages. For a look before grading ends.
        self.missing = missing
        self.names: list[str] = []
        self.skipped: Counter[str] = Counter()
        self.examples: dict[str, Example] = {}
        self._dropped: dict[tuple[str, str], Variant | None] = {}
        judged, unknown = load_judgments(), load_unknown()
        for path in sorted((HOME / "candidates").glob("*.json")):
            if max_index and index_of(path.stem) > max_index:
                continue
            if public_only and not path.stem.startswith("pub"):
                continue
            record = json.loads(path.read_text())
            grades = judged.get(record["id"], {})
            gone = frozenset(unknown.get(record["id"], set()))
            built = self._variant(record["q"], record, grades, gone)
            if built is None:
                self.skipped["not fully collected or graded"] += 1
                continue
            base, failed = built
            self.examples[record["id"]] = Example(
                record["id"], record["q"], record, grades, gone, failed, base
            )
        self.ids = sorted(self.examples)
        self.public = [q for q in self.ids if q.startswith("pub")]
        # Training queries, and the private queries nothing is trained or chosen on.
        self.train = [q for q in self.ids if not held_out(q)]
        self.held = [q for q in self.ids if held_out(q)]
        self.page_cols = [i for i, n in enumerate(self.names) if n in PAGE_FEATURES]

    def _variant(
        self,
        query: str,
        record: dict[str, Any],
        grades: dict[str, int | None],
        unknown: frozenset[str],
        drop: str | None = None,
    ) -> tuple[Variant, frozenset[str]] | None:
        built = engine_lists(record, self.engines, drop)
        if built is None:
            return None
        lists, failed = built
        full: tuple[FusedResult, ...] = tuple(fuse(lists))
        # Results that are meant to be graded. Pages that failed only because of this
        # eval's volume are unknown, in no order; a training query collected for volume
        # has one result in two graded on purpose (pool.graded).
        wanted = [
            i
            for i, f in enumerate(full)
            if f.result.url not in unknown and graded(record["id"], f.result.url)
        ]
        place = tuple(i for i in wanted if full[i].result.url in grades)
        if not place or len(wanted) - len(place) > self.missing * len(wanted):
            return None
        # Features come from the whole list, as hearth computes them when it ranks; a list
        # cut down to its graded results would report another pool, other siblings and
        # other word rarity than the search the model is served on. Then the graded rows
        # are kept.
        kept = set(place)
        listing = listing_features(query, full, self.engines, failed)
        pages = page_features(
            query,
            full,
            [page_text(f.result.url) if i in kept else None for i, f in enumerate(full)],
        )
        rows = [{**listing[i], **pages[i]} for i in place]
        self.names = self.names or list(rows[0])
        fused = tuple(full[i] for i in place)
        labels = tuple(grades[f.result.url] or 0 for f in fused)
        matrix = np.array([[row[n] for n in self.names] for row in rows], float)
        return Variant(fused, labels, matrix, full, place), failed

    def dropped(self, q: str, engine: str) -> Variant | None:
        """The query as it would look with one more engine not answering."""
        if (q, engine) not in self._dropped:
            e = self.examples[q]
            built = None
            if engine not in e.failed and len(self.engines) - len(e.failed) >= 3:
                built = self._variant(e.query, e.record, e.grades, e.unknown, drop=engine)
            self._dropped[q, engine] = built[0] if built else None
        return self._dropped[q, engine]

    def masked(self, matrix: Any, read: Any) -> Any:
        """The matrix with page evidence only for the results marked read."""
        out = matrix.copy()
        out[np.ix_(~read, self.page_cols)] = np.nan
        return out


def fit(data: Data, train: list[str], seed: int, engine_dropout: bool) -> Any:
    rng = np.random.default_rng(seed)
    X, y, group = [], [], []

    def add(v: Variant, masks: list[Any]) -> None:
        for read in masks:
            X.append(data.masked(v.matrix, read))
            y.append(v.labels)
            group.append(len(v.labels))

    for q in train:
        example = data.examples[q]
        # Where each result stands in the whole list: "the first 10 read" means the first
        # 10 hearth would read, also when only some of them are graded.
        place = np.array(example.base.place)
        random_reads = [rng.random(len(place)) < share for share in (0.3, 0.6)]
        add(example.base, [place < 0, place < 5, place < 10, place < 20, place >= 0, *random_reads])
        if engine_dropout:
            alive = [e for e in data.engines if e not in example.failed]
            down = data.dropped(q, alive[int(rng.integers(len(alive)))])
            if down:
                place = np.array(down.place)
                add(down, [place < 0, place < 10, place >= 0])
    model = lgb.LGBMRanker(**PARAMS, random_state=seed)
    model.fit(np.vstack(X), np.concatenate(y), group=group)
    return model


def order(urls: tuple[str, ...], scores: Any) -> list[str]:
    # Equal scores keep the formula's order, as in hearth.search.ranker.
    return [urls[i] for i in sorted(range(len(urls)), key=lambda i: (-scores[i], i))]


def nothing_read(v: Variant) -> Any:
    return np.zeros(len(v.urls), bool)


def conditions(model: Any, data: Data, q: str) -> dict[str, list[str]]:
    """The orders one model gives a query: nothing read, its own first N read, all read."""
    v = data.examples[q].base
    names = ("instant", "all", *(f"deep {d}" for d in DEPTHS),
             *(f"deep 10 in {s}" for s in DEADLINES_S))  # fmt: skip
    if not query_terms(data.examples[q].query):
        # hearth keeps the formula's order for a query with no word it can match.
        return {name: list(v.urls) for name in names}
    instant = model.predict(data.masked(v.matrix, nothing_read(v)))
    out = {"instant": order(v.urls, instant), "all": order(v.urls, model.predict(v.matrix))}
    rank = np.argsort(np.argsort(-instant, kind="stable"), kind="stable")
    for depth in DEPTHS:
        out[f"deep {depth}"] = order(v.urls, model.predict(data.masked(v.matrix, rank < depth)))
    took = np.array([page_seconds(url) for url in v.urls])
    for limit in DEADLINES_S:
        in_time = (rank < 10) & (took <= limit)
        out[f"deep 10 in {limit}"] = order(v.urls, model.predict(data.masked(v.matrix, in_time)))
    return out


def average(rows: list[dict[str, float]]) -> dict[str, float]:
    return {k: statistics.fmean(r[k] for r in rows) for k in rows[0]}


def report(data: Data, label: str, per_repeat: list[Scores], ref: Scores) -> None:
    qs = sorted(ref)

    def mean(q: str, k: str) -> float:
        return statistics.fmean(r[q][k] for r in per_repeat)

    d = {q: mean(q, "ndcg10") - ref[q]["ndcg10"] for q in qs}
    d5 = [mean(q, "ndcg5") - ref[q]["ndcg5"] for q in qs]
    lo, hi = bootstrap(list(d.values())) if any(d.values()) else (0.0, 0.0)
    line = (
        f"{label:38s} {statistics.fmean(mean(q, 'ndcg10') for q in qs):.3f} {statistics.fmean(d.values()):+.3f} [{lo:+.3f},{hi:+.3f}]"
        f"  @5 {statistics.fmean(d5):+.3f}  dead@5 {statistics.fmean(mean(q, 'dead5') for q in qs):.3f}"
        f"  W/L {sum(v > 1e-9 for v in d.values()):3d}/{sum(v < -1e-9 for v in d.values()):<3d}"
    )
    slices = {
        "prv": [q for q in qs if q.startswith("prv")],
        "pub": [q for q in qs if q.startswith("pub")],
        "syn": [q for q in qs if has_search_syntax(data.examples[q].query)],
    }
    for tag, members in slices.items():
        if members:
            line += f" {tag} {statistics.fmean(d[q] for q in members):+.3f}"
    print(line, flush=True)


def evaluate(data: Data, args: argparse.Namespace) -> None:
    # A fixed training set scored on queries outside it, or folds over the training queries.
    fixed: list[str] | None = {"public": data.public, "holdout": data.train}.get(args.protocol)
    if fixed is None:
        scored = data.train
    elif args.protocol == "public":
        scored = [q for q in data.ids if not q.startswith("pub")]
    else:
        scored = data.held
    print(f"protocol {args.protocol}: {len(scored)} queries scored"
          + (f", trained on {trained_on(data, fixed)}" if fixed is not None else ""), flush=True)  # fmt: skip

    def grade(q: str, urls: list[str] | tuple[str, ...]) -> dict[str, float]:
        return metrics(list(urls), data.examples[q].grades, False)

    def instant_order(model: Any, v: Variant) -> list[str]:
        return order(v.urls, model.predict(data.masked(v.matrix, nothing_read(v))))

    ref = {q: grade(q, data.examples[q].base.urls) for q in scored}
    down_ref: Scores = {}
    results: dict[str, list[Scores]] = {}
    for seed in range(args.repeats):
        shuffled = data.train[:]
        random.Random(seed).shuffle(shuffled)
        folds = (
            [scored]
            if fixed is not None
            else [shuffled[i :: args.folds] for i in range(args.folds)]
        )
        run: dict[str, Scores] = {}
        for held in folds:
            train = fixed if fixed is not None else [q for q in data.train if q not in set(held)]
            model = fit(data, train, seed, args.engine_dropout)
            for q in held:
                for name, urls in conditions(model, data, q).items():
                    run.setdefault(name, {})[q] = grade(q, urls)
                # One engine down: the model and the formula on the same thinner lists.
                downs = [v for e in data.engines if (v := data.dropped(q, e))]
                if downs:
                    down_ref[q] = average([grade(q, v.urls) for v in downs])
                    run.setdefault("down", {})[q] = average(
                        [grade(q, instant_order(model, v)) for v in downs]
                    )
        for name, values in run.items():
            results.setdefault(name, []).append(values)
    report(data, "formula (today's order)", [ref], ref)
    report(data, "model, nothing read", results["instant"], ref)
    for depth in DEPTHS:
        report(data, f"model, its first {depth} read", results[f"deep {depth}"], ref)
    report(data, "model, every page read", results["all"], ref)
    for limit in DEADLINES_S:
        report(
            data, f"model, first 10, those back in {limit} s", results[f"deep 10 in {limit}"], ref
        )
    if "down" in results:
        report(data, "formula, one engine down", [down_ref], down_ref)
        report(data, "model, one engine down, nothing read", results["down"], down_ref)


def trained_on(data: Data, train: list[str]) -> str:
    public = sum(q.startswith("pub") for q in train)
    private = len(train) - public
    return f"{public} public queries" + (f" and {private} private ones" if private else "")


def write(data: Data, engine_dropout: bool) -> int:
    model = fit(data, data.train, 0, engine_dropout)
    notes = (
        f"{PARAMS['n_estimators']} boosted trees of at most {PARAMS['num_leaves']} leaves "
        f"({PARAMS['objective']}), trained on {trained_on(data, data.train)}"
        " (public: evals/ranking/queries.jsonl)"
        + (
            f"; {len(data.held)} more private queries are held out as its test set"
            if data.held
            else ""
        )
    )
    payload = export_model(model.booster_.dump_model(), data.names, data.engines, notes)
    stored = TreeModel(ModelPayload.model_validate(payload))
    worst = 0.0
    for q in data.ids:
        v = data.examples[q].base
        place = np.arange(len(v.urls))
        for read in (place < 0, place < 10, place >= 0):
            X = data.masked(v.matrix, read)
            rows = [dict(zip(data.names, map(float, line), strict=True)) for line in X]
            gap = np.abs(np.array(stored.score(rows)) - model.predict(X))
            worst = max(worst, float(np.max(gap)))
    print(f"hearth reproduces the trained model's scores within {worst:.2e} "
          f"({len(data.ids)} queries, 3 read sets each)")  # fmt: skip
    differ = orders_differ(data, model, stored)
    print(f"hearth's own ranking gives another order than the trained model on {differ} queries")
    if worst > 1e-9 or differ:
        print("NOT WRITTEN: the stored model does not reproduce the trained one", file=sys.stderr)
        return 1
    MODEL_PATH.write_text(json.dumps(payload, separators=(",", ":")) + "\n")
    print(f"wrote {MODEL_PATH} ({MODEL_PATH.stat().st_size // 1024} KB, "
          f"trained on {trained_on(data, data.train)})")  # fmt: skip
    return 0


def orders_differ(data: Data, model: Any, stored: TreeModel) -> int:
    """Queries that `hearth.search.ranker.rank` orders differently from the trained model.

    The whole serving path (features, stored trees, tie-breaks) against the path the
    report was computed on: with nothing read, and with every page read.
    """
    differ = 0
    for example in data.examples.values():
        if not model_applies(stored, data.engines, example.failed):
            continue
        if not query_terms(example.query):
            continue
        v = example.base
        pages = {url: page_text(url) for url in v.urls}
        graded_urls = set(v.urls)
        for read, known in ((nothing_read(v), None), (~nothing_read(v), pages)):
            # hearth ranks the whole list; the graded results are then read off its order.
            served = rank(example.query, v.full, data.engines, example.failed,
                          pages=known, model=stored)  # fmt: skip
            trained = order(v.urls, model.predict(data.masked(v.matrix, read)))
            differ += [f.result.url for f in served if f.result.url in graded_urls] != trained
    return differ


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--protocol", choices=("cv", "holdout", "public"), default="cv")
    ap.add_argument("--folds", type=int, default=10)
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--max-index", type=int, default=0)
    ap.add_argument("--engine-dropout", action="store_true")
    ap.add_argument("--without", help="train and score as if this engine were never asked")
    ap.add_argument("--no-report", action="store_true")
    ap.add_argument("--queries", choices=("all", "public"), default="all",
                    help="public: load only the public queries, to choose a setting "
                    "without looking at the private ones")  # fmt: skip
    ap.add_argument("--allow-missing", type=float, default=0.0,
                    help="score a query although this share of its results is not graded yet")  # fmt: skip
    ap.add_argument("--trees", type=int, default=PARAMS["n_estimators"])
    ap.add_argument("--leaves", type=int, default=PARAMS["num_leaves"])
    ap.add_argument("--write", action="store_true",
                    help=f"train on the training queries and write {MODEL_PATH.name}")  # fmt: skip
    args = ap.parse_args()
    PARAMS.update(n_estimators=args.trees, num_leaves=args.leaves)
    engines = tuple(e for e in ENGINE_ORDER if e != args.without)
    data = Data(engines, args.max_index, args.queries == "public", args.allow_missing)
    print(f"{len(data.ids)} queries ({len(data.public)} public, {len(data.held)} held out), "
          f"{sum(len(e.base.urls) for e in data.examples.values())} results, "
          f"{len(data.names)} features; skipped {dict(data.skipped)}"
          + (f"; without {args.without}" if args.without else ""), flush=True)  # fmt: skip
    if not args.no_report:
        evaluate(data, args)
    return write(data, args.engine_dropout) if args.write else 0


if __name__ == "__main__":
    sys.exit(main())
