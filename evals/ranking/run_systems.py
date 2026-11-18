"""Order every query's candidate pool with each system and save the runs.

    python -m evals.ranking.run_systems [--only fusion] [--models ettin-17m ...]

A run is <home>/ranking/runs/<system>.json: {query id: [[url, score], ...]} best first, plus
the milliseconds each query took. Rerankers see only what a search result carries: title,
URL and snippet. Queries whose pool has fewer than three answering engines are skipped.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys

from evals.ranking.pool import (
    HOME,
    Pool,
    current_score,
    index_of,
    load_pool,
    ordered,
    rrf_score,
    text_of,
)

MODELS = {
    "minilm-l6": ("ms-marco-MiniLM-L6-v2", "onnx/model.onnx"),
    "minilm-l6-int8": ("ms-marco-MiniLM-L6-v2", "onnx/model_qint8_arm64.onnx"),
    "ettin-17m": ("ettin-reranker-17m-v1", "onnx/model.onnx"),
    "ettin-17m-int8": ("ettin-reranker-17m-v1", "onnx/model_qint8_arm64.onnx"),
    "ettin-32m": ("ettin-reranker-32m-v1", "onnx/model.onnx"),
    "ettin-32m-int8": ("ettin-reranker-32m-v1", "onnx/model_qint8_arm64.onnx"),
    "ettin-68m": ("ettin-reranker-68m-v1", "onnx/model.onnx"),
    "ettin-68m-int8": ("ettin-reranker-68m-v1", "onnx/model_qint8_arm64.onnx"),
    "hs-rerank-1": ("hs-rerank-1", "onnx/model.onnx"),
}


def pools(minimum_engines: int = 3, max_index: int = 0) -> list[Pool]:
    loaded = [
        load_pool(path)
        for path in sorted((HOME / "candidates").glob("*.json"))
        if not max_index or index_of(path.stem) <= max_index
    ]
    return [p for p in loaded if 5 - len(p.failed_engines) >= minimum_engines and p.candidates]


def save(name: str, run: dict[str, list[tuple[str, float]]], millis: dict[str, float]) -> None:
    out = HOME / "runs"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{name}.json").write_text(json.dumps({"run": run, "ms": millis}))
    if millis:
        values = sorted(millis.values())
        p95 = values[int(len(values) * 0.95) - 1]
        print(
            f"{name:24s} {len(run):4d} queries  median {statistics.median(values):7.1f} ms  p95 {p95:7.1f} ms"
        )
    else:
        print(f"{name:24s} {len(run):4d} queries")


def fusion(all_pools: list[Pool]) -> None:
    for name, score in (("current", current_score), ("rrf60", rrf_score)):
        run = {
            p.id: [(c.url, s) for c, s in ordered(p, [score(c) for c in p.candidates])]
            for p in all_pools
        }
        save(name, run, {})


def rerank(all_pools: list[Pool], names: list[str], styles: list[str], threads: int) -> None:
    # Heavy imports only when a model is asked for.
    from evals.ranking.rerankers import OnnxReranker  # noqa: PLC0415

    for name in names:
        folder, variant = MODELS[name]
        model = OnnxReranker(HOME / "models" / folder, variant, threads=threads)
        model.score("warm up", ["warm up"])
        for style in styles:
            run: dict[str, list[tuple[str, float]]] = {}
            millis: dict[str, float] = {}
            for p in all_pools:
                scores, elapsed = model.timed(p.query, [text_of(c, style) for c in p.candidates])
                run[p.id] = [(c.url, s) for c, s in ordered(p, scores)]
                millis[p.id] = elapsed
            save(f"{name}.{style}", run, millis)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", choices=("fusion", "rerank"))
    parser.add_argument("--models", nargs="*", default=list(MODELS))
    parser.add_argument("--styles", nargs="*", default=["ts", "tus"])
    parser.add_argument("--threads", type=int, default=0)
    parser.add_argument("--max-index", type=int, default=0, help="only queries numbered up to this")
    args = parser.parse_args()
    all_pools = pools(max_index=args.max_index)
    sizes = [len(p.candidates) for p in all_pools]
    print(f"{len(all_pools)} pools; candidates median {statistics.median(sizes)}, max {max(sizes)}")
    if args.only != "rerank":
        fusion(all_pools)
    if args.only != "fusion":
        rerank(all_pools, args.models, args.styles, args.threads)
    return 0


if __name__ == "__main__":
    sys.exit(main())
