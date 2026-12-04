"""Score every saved run against the judgments and compare each with today's order.

    python -m evals.ranking.score [--by-category] [--baseline current] [--readable-only]

A page hearth could not read counts as grade 0: for an agent that result is a dead end.
`--readable-only` drops those pages from every list instead, which scores relevance alone.
Only queries whose whole pool is judged are scored. The interval is a paired bootstrap over
queries (95%), so it says how sure the difference from the baseline is.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import statistics
import sys
from collections import defaultdict

from evals.ranking.pool import HOME

Grades = dict[str, int | None]  # url -> grade, None when the page was unreadable


def dcg(grades: list[int]) -> float:
    total: float = sum((2**g - 1) / math.log2(rank + 1) for rank, g in enumerate(grades, 1))
    return total


def ndcg(ranked: list[int], judged: list[int], k: int) -> float:
    ideal = dcg(sorted(judged, reverse=True)[:k])
    return dcg(ranked[:k]) / ideal if ideal else 0.0


def reciprocal_rank(ranked: list[int], k: int = 10, threshold: int = 2) -> float:
    return next((1.0 / r for r, g in enumerate(ranked[:k], 1) if g >= threshold), 0.0)


def metrics(urls: list[str], grades: Grades, readable_only: bool) -> dict[str, float]:
    if readable_only:
        urls = [u for u in urls if grades[u] is not None]
    ranked = [grades[u] or 0 for u in urls]
    judged = [g or 0 for g in grades.values()]
    return {
        "ndcg10": ndcg(ranked, judged, 10),
        "ndcg5": ndcg(ranked, judged, 5),
        "mrr": reciprocal_rank(ranked),
        "useful5": float(any(g >= 2 for g in ranked[:5])),
        "exact3": float(any(g == 3 for g in ranked[:3])),
        "dead5": sum(1 for u in urls[:5] if grades[u] is None) / 5,
    }


def bootstrap(deltas: list[float], rounds: int = 5000) -> tuple[float, float]:
    rng = random.Random(7)
    means = sorted(statistics.fmean(rng.choices(deltas, k=len(deltas))) for _ in range(rounds))
    return means[int(rounds * 0.025)], means[int(rounds * 0.975)]


def split_judgments(record: dict[str, dict[str, object]]) -> tuple[Grades, set[str]]:
    """The grades of one query, and the pages whose outcome is unknown (see pool.volume_failure)."""
    unknown = {url for url, item in record.items() if item.get("unknown")}
    grades: Grades = {}
    for url, item in record.items():
        grade = item["grade"]
        if url not in unknown and (grade is None or isinstance(grade, int)):
            grades[url] = grade
    return grades, unknown


def load_judgments() -> dict[str, Grades]:
    return {
        path.stem: split_judgments(json.loads(path.read_text()))[0]
        for path in (HOME / "judgments").glob("*.json")
    }


def load_unknown() -> dict[str, set[str]]:
    return {
        path.stem: split_judgments(json.loads(path.read_text()))[1]
        for path in (HOME / "judgments").glob("*.json")
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--baseline", default="current")
    parser.add_argument("--by-category", action="store_true")
    parser.add_argument("--readable-only", action="store_true")
    parser.add_argument("--match", default="", help="only systems whose name contains this")
    args = parser.parse_args()
    judged, unknown = load_judgments(), load_unknown()
    runs = {p.stem: json.loads(p.read_text()) for p in sorted((HOME / "runs").glob("*.json"))}
    base_run = runs[args.baseline]["run"]
    usable = sorted(
        q for q, grades in judged.items()
        if q in base_run and all(url in grades or url in unknown[q] for url, _ in base_run[q])
    )  # fmt: skip
    print(f"{len(usable)} queries with a fully judged pool (of {len(base_run)} in the runs)")
    if not usable:
        return 1
    scores: dict[str, dict[str, dict[str, float]]] = defaultdict(dict)
    for name, data in runs.items():
        if args.match and args.match not in name and name != args.baseline:
            continue
        for q in usable:
            if q in data["run"]:
                urls = [url for url, _ in data["run"][q] if url not in unknown[q]]
                scores[name][q] = metrics(urls, judged[q], args.readable_only)
    groups = {"all": usable}
    if args.by_category:
        for q in usable:
            groups.setdefault("public" if q.startswith("pub") else "private", []).append(q)
    for group, members in groups.items():
        print(f"\n== {group} ({len(members)} queries) ==")
        print(
            f"{'system':22s} {'nDCG@10':>8s} {'nDCG@5':>7s} {'MRR':>6s} {'useful@5':>9s} {'exact@3':>8s} {'dead@5':>7s}   delta nDCG@10 vs {args.baseline} [95%]      W/L   ms"
        )
        rows = []
        for name, per_query in scores.items():
            if not all(q in per_query for q in members):
                continue
            mean = {
                m: statistics.fmean(per_query[q][m] for q in members) for m in per_query[members[0]]
            }
            deltas = [per_query[q]["ndcg10"] - scores[args.baseline][q]["ndcg10"] for q in members]
            low, high = bootstrap(deltas) if name != args.baseline else (0.0, 0.0)
            wins, losses = sum(d > 1e-9 for d in deltas), sum(d < -1e-9 for d in deltas)
            millis = runs[name].get("ms") or {}
            ms = f"{statistics.median(millis[q] for q in members):6.0f}" if millis else "     -"
            rows.append(
                (
                    mean["ndcg10"],
                    f"{name:22s} {mean['ndcg10']:8.3f} {mean['ndcg5']:7.3f} {mean['mrr']:6.3f} {mean['useful5']:9.2f} {mean['exact3']:8.2f} {mean['dead5']:7.2f}   {statistics.fmean(deltas):+.3f} [{low:+.3f}, {high:+.3f}]   {wins:3d}/{losses:<3d} {ms}",
                )
            )
        for _, line in sorted(rows, reverse=True):
            print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
