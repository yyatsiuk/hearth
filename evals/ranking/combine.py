"""Derive mixed orders from saved runs: a reranker's score blended with rank fusion.

    python -m evals.ranking.combine --reranker ettin-17m-int8.tus [--weights 0.5 0.7 0.9]

Both scores are scaled to 0..1 inside each query before mixing, so the weight means the
same thing for every query. `top20` variants rerank only the first twenty results of the
fused order and leave the tail where fusion put it.
"""

from __future__ import annotations

import argparse
import json
import sys

from evals.ranking.pool import HOME


def scaled(scores: dict[str, float]) -> dict[str, float]:
    low, high = min(scores.values()), max(scores.values())
    span = high - low
    return {url: (value - low) / span if span else 0.0 for url, value in scores.items()}


def mixed(model: dict[str, float], fusion: dict[str, float], weight: float) -> list[list[object]]:
    a, b = scaled(model), scaled(fusion)
    order = sorted(a, key=lambda url: (-(weight * a[url] + (1 - weight) * b[url]), url))
    return [[url, weight * a[url] + (1 - weight) * b[url]] for url in order]


def head_only(model: dict[str, float], fusion_order: list[str], depth: int) -> list[list[object]]:
    head = sorted(fusion_order[:depth], key=lambda url: (-model[url], url))
    return [[url, model[url]] for url in head] + [[url, 0.0] for url in fusion_order[depth:]]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--reranker", required=True)
    parser.add_argument("--fusion", default="rrf60")
    parser.add_argument("--weights", nargs="*", type=float, default=[0.5, 0.7, 0.9])
    parser.add_argument("--depth", type=int, default=20)
    args = parser.parse_args()
    runs = HOME / "runs"
    model = json.loads((runs / f"{args.reranker}.json").read_text())
    fusion = json.loads((runs / f"{args.fusion}.json").read_text())["run"]
    short = args.reranker.replace(".tus", "").replace(".ts", "")
    outputs: dict[str, dict[str, list[list[object]]]] = {
        f"{short}+{args.fusion}@{weight}": {} for weight in args.weights
    }
    outputs[f"{short}.top{args.depth}"] = {}
    for query, ranked in model["run"].items():
        model_scores = dict(ranked)
        fusion_scores = dict(fusion[query])
        for weight in args.weights:
            outputs[f"{short}+{args.fusion}@{weight}"][query] = mixed(
                model_scores, fusion_scores, weight
            )
        outputs[f"{short}.top{args.depth}"][query] = head_only(
            model_scores, [url for url, _ in fusion[query]], args.depth
        )
    for name, run in outputs.items():
        (runs / f"{name}.json").write_text(json.dumps({"run": run, "ms": model.get("ms", {})}))
        print(f"wrote {name} ({len(run)} queries)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
