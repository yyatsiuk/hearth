"""Benchmark 3's late-speech reserve. The original HN stream keeps its own seed and order."""

import hashlib
import json
import random
from collections.abc import Iterator
from dataclasses import asdict

from evals.capability.design_b3 import R8_POOLS, R8_RESERVE
from evals.capability.freeze_b3 import InputFreeze
from evals.capability.network import PoolError
from evals.capability.overlap import key
from evals.capability.pools_index import Candidate, Index
from evals.capability.qualify_extreme import VIDEO_FRAMES
from evals.capability.tasks import Record

RESERVE_LIMIT = 1_500


def reserve(index: Index, rng: random.Random, freeze: InputFreeze) -> Iterator[Candidate]:
    """Use the frozen order on resume. The story date does not freeze its vote count."""
    name = f"{R8_RESERVE}.json"
    path = freeze.folder / name
    digest = freeze.record().get(name)
    if digest is not None or path.exists():
        if not path.is_file():
            raise PoolError("missing frozen R8 reserve")
        body = path.read_bytes()
        if hashlib.sha256(body).hexdigest() != digest:
            raise PoolError("R8 reserve digest mismatch")
        return (Candidate(**item) for item in json.loads(body)["order"])

    days, ceiling = VIDEO_FRAMES["video-long"]
    used = {key(c.url) for c in index.long_videos}
    with index.net.observing() as fetched:
        records = index.hn(days, videos=True, points=20, below=ceiling)
    candidates = []
    for candidate in sorted(records):
        page = key(candidate.url)
        if page not in used:
            candidates.append(candidate)
            used.add(page)
    rng.shuffle(candidates)
    order = candidates[:RESERVE_LIMIT]
    snapshot = {
        "acquired_at": (max(fetched) if fetched else index.net.clock()).isoformat(),
        "order": [asdict(c) for c in order],
    }
    freeze.add(name, json.dumps(snapshot, sort_keys=True).encode())
    return iter(order)


def counts(entries: list[Record]) -> dict[str, dict[str, int]]:
    result = {}
    for family in R8_POOLS:
        attempts = [e for e in entries if e["row"] == "R8" and e["pool"] == family]
        result[family] = {
            "drawn": len(attempts),
            "qualified": sum(bool(e.get("qualified")) for e in attempts),
            "rejected": sum(e["decision"] == "rejected" for e in attempts),
            "kept": sum(e["decision"] == "kept" for e in attempts),
        }
    return result
