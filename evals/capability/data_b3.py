"""Benchmark 3's data-file reserve for full R4 and T1's data slots (PROTOCOL-3, 2026-12-13).

data.gov.au's format-filtered catalogue fell from 9,798 CSV and 5,597 XLSX datasets to 213
and 84 on 2026-12-13, and its deep pages took minutes or failed. When its frame is unusable,
a slot continues from this reserve: CATALOGUE_PAGES seeded pages of a second national CKAN
catalogue with the same format filter and sort, frozen on first use like the R8 reserve.
"""

import hashlib
import json
import math
import random
from collections.abc import Callable, Iterator
from dataclasses import asdict
from typing import Any
from urllib.parse import urlencode

from evals.capability.design_b3 import DATA_RESERVES
from evals.capability.freeze_b3 import InputFreeze
from evals.capability.network import PoolError
from evals.capability.pools_index import (
    CATALOGUE_PAGE,
    CATALOGUE_PATIENCE,
    Candidate,
    Index,
    dataset_candidate,
)

RESERVE_CATALOGUE = "https://data.gov.uk/api/action/package_search"
# Three pages of 1,000 datasets per format: a few requests build the order, and at the
# R4 keep rate of about 4% they hold well over the 13 R4 and 8 T1 tasks still open.
CATALOGUE_PAGES = 3

type Reserve = Callable[[Index, random.Random, InputFreeze], Iterator[Candidate]]


def _frozen(freeze: InputFreeze, name: str) -> list[Candidate] | None:
    path = freeze.folder / name
    digest = freeze.record().get(name)
    if digest is None and not path.exists():
        return None
    if not path.is_file():
        raise PoolError("missing frozen data reserve")
    body = path.read_bytes()
    if hashlib.sha256(body).hexdigest() != digest:
        raise PoolError("data reserve digest mismatch")
    return [Candidate(**item) for item in json.loads(body)["order"]]


def _records(index: Index, params: dict[str, str], rng: random.Random) -> list[Any]:
    total = index.api(RESERVE_CATALOGUE, **params, rows=0)["result"]["count"]
    pages = math.ceil(total / CATALOGUE_PAGE)
    records: list[Any] = []
    for number in sorted(rng.sample(range(pages), min(CATALOGUE_PAGES, pages))):
        start = number * CATALOGUE_PAGE
        query = urlencode(params | {"rows": CATALOGUE_PAGE, "start": start})
        page = index.source(RESERVE_CATALOGUE + "?" + query, patience=CATALOGUE_PATIENCE)
        result = page.json()["result"]
        if len(result["results"]) < min(CATALOGUE_PAGE, result["count"] - start):
            raise PoolError("reserve catalogue page is incomplete; retry with the same seed")
        records.extend(result["results"])
    return records


def reserve(fmt: str) -> Reserve:
    """The frozen reserve order for one format, built on first use."""

    def draw(index: Index, rng: random.Random, freeze: InputFreeze) -> Iterator[Candidate]:
        name = f"{DATA_RESERVES[fmt]}.json"
        frozen = _frozen(freeze, name)
        if frozen is not None:
            return iter(frozen)
        params = {"fq": f'res_format:"{fmt.upper()}"', "sort": "id asc"}
        # A page that stops the build is not cached, so the resume builds the same order.
        with index.net.held(), index.net.observing() as fetched:
            records = _records(index, params, rng)
        found = (dataset_candidate(record, fmt, rng) for record in records)
        order = [c for c in found if c is not None]
        rng.shuffle(order)
        snapshot = {
            "acquired_at": (max(fetched) if fetched else index.net.clock()).isoformat(),
            "catalogue": RESERVE_CATALOGUE,
            "order": [asdict(c) for c in order],
        }
        freeze.add(name, json.dumps(snapshot, sort_keys=True).encode())
        return iter(order)

    return draw
