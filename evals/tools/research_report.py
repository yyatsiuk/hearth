"""Recount paired scored JSONL files without network access, including per-fact failure causes."""

from __future__ import annotations

import argparse
import json
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

Run = dict[tuple[str, str], dict[str, Any]]  # (question id, tool) -> its scored row


def load(path: Path) -> Run:
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    by_key = {(r["id"], r["tool"]): r for r in rows}
    if len(by_key) != len(rows):
        raise ValueError(f"Duplicate tool observation in {path}")
    return by_key


def summary(rows: list[dict[str, Any]]) -> str:
    return "/".join(
        str(sum(r[col] for r in rows)) for col in ("all_sources", "complete", "all_dated")
    )


def complete_across_calls(rows: list[dict[str, Any]]) -> int:
    observations: dict[str, list[list[bool]]] = defaultdict(list)
    for r in rows:
        observations[r["id"]].append([f["answer"] for f in r["facts"]])
    return sum(
        all(any(tool_hits) for tool_hits in zip(*calls, strict=True))
        for calls in observations.values()
    )


def report(before: Run, after: Run) -> None:
    if set(before) != set(after):
        raise ValueError("Runs cover different questions or tools")
    kinds = sorted({r["kind"] for r in before.values()})
    print(
        "| Kind | Tasks | Evidence B → A | Deep search B → A | Supplied URL B → A | Combined complete |"
    )
    print("|---|---:|---|---|---|---|")
    for kind in [*kinds, "Total"]:
        groups = []
        for tool in ("evidence", "search", "scrape"):
            keys = [
                k
                for k, r in before.items()
                if k[1] == tool and (kind == "Total" or r["kind"] == kind)
            ]
            if tool == "evidence":
                total = len(keys)
            groups.append(
                f"{summary([before[k] for k in keys])} → {summary([after[k] for k in keys])}"
                if keys
                else "—"
            )
        combined = [
            complete_across_calls(
                [r for r in data.values() if kind == "Total" or r["kind"] == kind]
            )
            for data in (before, after)
        ]
        print(f"| {kind} | {total} | " + " | ".join(groups) + f" | {combined[0]} → {combined[1]} |")
    print("\nCause counts use required source/answer pairs as the denominator.")
    for tool in ("evidence", "search", "scrape"):
        pair = []
        for data in (before, after):
            rows = [r for r in data.values() if r["tool"] == tool]
            counts = Counter(f["cause"] or "supported" for r in rows for f in r["facts"])
            pair.append(counts)
        print(f"\n{tool}")
        for cause in sorted(set(pair[0]) | set(pair[1]), key=lambda x: (-pair[0][x], x)):
            print(f"{cause}: {pair[0][cause]} -> {pair[1][cause]}")
        for label, data in (("before", before), ("after", after)):
            rows = [r for r in data.values() if r["tool"] == tool]
            shown = [f for r in rows for f in r["facts"] if f["rank"]]
            print(
                label,
                "median characters",
                statistics.median(r["characters"] for r in rows),
                "median seconds",
                statistics.median(r["seconds"] for r in rows),
                "median accepted rank",
                statistics.median(f["rank"] for f in shown) if shown else "—",
                "dated accepted rows",
                f"{sum(f['dated'] for f in shown)}/{len(shown)}",
            )
    deep = [r for r in after.values() if r["tool"] == "search"]
    bare = sum(all(f["listing_answer"] for f in r["facts"]) for r in deep)
    print(
        f"Same deep replies, listings alone vs with page passages: {bare} → {sum(r['complete'] for r in deep)}"
    )
    for panel in sorted({r["panel"] for r in before.values()}):
        in_panel = [[r for r in data.values() if r["panel"] == panel] for data in (before, after)]
        print(
            f"{panel} panel, combined complete: {complete_across_calls(in_panel[0])} → {complete_across_calls(in_panel[1])} of {len({r['id'] for r in in_panel[0]})}"
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    args = parser.parse_args()
    report(load(args.before), load(args.after))
