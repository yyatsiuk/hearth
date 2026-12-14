"""Benchmark 3's walled-page reserve for W3. The original walled list keeps its seed and order."""

import hashlib
import json
import random
from collections.abc import Iterator
from dataclasses import asdict

from evals.capability.controls_b3 import wall_article
from evals.capability.design_b3 import W3_RESERVE
from evals.capability.freeze_b3 import InputFreeze
from evals.capability.network import PoolError
from evals.capability.overlap import key
from evals.capability.pools_index import Candidate, Index

RESERVE_DAYS = 365
RESERVE_POINTS = 100
RESERVE_LIMIT = 1_500


def reserve(index: Index, rng: random.Random, freeze: InputFreeze) -> Iterator[Candidate]:
    """Subscription articles linked from HN stories, frozen on first use like the R8 reserve."""
    name = f"{W3_RESERVE}.json"
    path = freeze.folder / name
    digest = freeze.record().get(name)
    if digest is not None or path.exists():
        if not path.is_file():
            raise PoolError("missing frozen W3 reserve")
        body = path.read_bytes()
        if hashlib.sha256(body).hexdigest() != digest:
            raise PoolError("W3 reserve digest mismatch")
        return (Candidate(**item) for item in json.loads(body)["order"])

    used = {key(c.url) for c in index.shared + index.tranco() if wall_article(c.url)}
    with index.net.observing() as fetched:
        records = index.hn(RESERVE_DAYS, points=RESERVE_POINTS)
    candidates = []
    for candidate in sorted(records):
        page = key(candidate.url)
        if wall_article(candidate.url) and page not in used:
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
