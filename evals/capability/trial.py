"""Before freeze, exercise each source and build a private trial gold without model calls."""

import argparse
import json
import re
from collections import Counter
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from evals.capability.grade_rules import code_hashes
from evals.capability.network import PoolError, QuotaError, Reject
from evals.capability.pools import LiveSource
from evals.capability.sample import Data, Source, _rng
from evals.neutral.sample import external, write_private

# Fourteen source/format checks, plus the shared frames used for other task types.
# Never substitute another provider for an exhausted trial frame.
SOURCES = {
    "B1": ("tranco",),
    "B2": ("arxiv", "nist", "gao", "scotus", "rfc-pdf"),
    "B3": ("csv", "xlsx"),
    "B4": ("rfc", "w3c", "man7"),
    "B6": ("pypi", "github"),
    "B7": ("video",),
}
REUSED = {
    "A1": ("docs",),
    "A2": ("shared",),
    "B1": ("js-primary",),
    "B5": ("docs",),
    "C1": ("docs",),
    "C2": ("mixed",),
}


def trial_gold(row: str, evidence: Data) -> Data:
    """Use the captured exact value or an exact phrase from the sampled prose block."""
    locator = evidence["locator"]
    if evidence.get("walled"):
        gold = evidence["cause"]
        if gold not in {"login", "paywall"}:
            raise Reject("independent capture has no gold behind visitor check")
        kind = "wall"
    elif row in {"B3", "B5", "B6", "C1", "C2"}:
        gold = evidence.get("answer")
        if not isinstance(gold, str) or not gold.strip():
            raise Reject("missing trial answer")
        if row == "B5":
            gold = code_hashes(gold)[0]
        kind = "exact"
    else:
        # A source smoke check has a mechanical transcription target, without authoring facts.
        phrase = re.findall(r"\S+", evidence["blocks"][0])[:12]
        if not phrase:
            raise Reject("empty trial passage")
        gold = " ".join(phrase)
        kind = "first words at locator"
    return {"locator": locator, "kind": kind, "gold": gold}


def _one_source(
    source: Source, seed: str, n: int, entry: Data, log: Callable[[Data], None]
) -> None:
    row, family = entry["row"], entry["source"]
    candidates = source.stream(family, _rng(seed, row, family, "trial-pool"))
    # Bound rejected candidates on sparse eligibility frames (notably B1).
    for attempt in range(1, 1501):
        candidate = next(candidates, None)
        if candidate is None:
            raise PoolError("trial source exhausted")
        try:
            source.check(candidate.url)
            url, evidence = source.capture(
                row, n, candidate, _rng(seed, row, family, attempt, "trial-capture")
            )
            source.check(url)
            gold = trial_gold(row, evidence)
        except Reject as reason:
            log(entry | {"attempt": attempt, "decision": "rejected", "reason": str(reason)})
            continue
        log(entry | {"attempt": attempt, "decision": "captured", "url": url, **gold})
        return
    raise PoolError("trial candidate limit reached")


def run(source: Source, seed: str, log: Callable[[Data], None]) -> bool:
    complete = True
    for group, plan in (("source", SOURCES), ("reused", REUSED)):
        for row, families in plan.items():
            for n, family in enumerate(families, start=1):
                entry = {"row": row, "source": family, "group": group}
                try:
                    _one_source(source, seed, n, entry, log)
                except PoolError as error:
                    log(entry | {"decision": "failed", "reason": str(error)})
                    # Quotas apply across frames. A missing source need not hide other failures.
                    if isinstance(error, QuotaError):
                        return False
                    complete = False
    return complete


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--as-of", type=datetime.fromisoformat, required=True)
    parser.add_argument("--private", type=Path, required=True)
    parser.add_argument("--private-evals", type=Path)
    args = parser.parse_args()
    if args.as_of.utcoffset() is None:
        parser.error("as-of requires an explicit time zone")
    root = external(args.private)
    if (root / "draw.json").exists():
        parser.error("use a separate private directory for the trial")
    source = LiveSource.open(root, args.as_of, private_evals=args.private_evals)
    seed = "source-trial-" + args.as_of.isoformat()
    manifest = root / "trial.json"
    meta = json.dumps({"as_of": args.as_of.isoformat(), "seed": seed}).encode()
    if manifest.exists() and manifest.read_bytes() != meta:
        parser.error("this trial directory names a different date")
    write_private(manifest, meta)
    ledger = root / "trial-journal.jsonl"
    totals: Counter[str] = Counter()
    write_private(ledger, b"")

    def record(item: Data) -> None:
        totals[item["decision"]] += 1
        with ledger.open("a") as stream:
            stream.write(json.dumps(item) + "\n")

    success = run(source, seed, record)
    print(json.dumps(dict(totals), sort_keys=True))
    if not success:
        raise SystemExit("trial incomplete; inspect the private trial journal")


if __name__ == "__main__":
    main()
