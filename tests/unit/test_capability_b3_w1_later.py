"""W1's later passes: the retailers with a keep again, until a pass yields nothing."""

from __future__ import annotations

import random
from collections.abc import Callable, Iterator
from typing import Any
from urllib.parse import urlsplit

from evals.capability import sample
from evals.capability.design_b3 import B3, W1_SECOND
from evals.capability.network import Reject
from evals.capability.pools_index import Candidate
from evals.capability.shops_b3 import (
    SECOND_KIND,
    SecondRun,
    later_pages,
    product_key,
    second_candidates,
)
from evals.capability.tasks import Record

from tests.unit.test_capability_b3_r8 import write

SEED = "0123456789abcdef"


def _sheet(n: int) -> str:
    return "Retailer,Domain\n" + "\n".join(f"Shop {i},shop-{i}.example" for i in range(n))


def _sitemaps(pages: int) -> Callable[[str], str]:
    def fetch(url: str) -> str:
        if not url.endswith("/sitemap.xml"):
            raise Reject("product sitemap refused")
        host = urlsplit(url).hostname
        locs = "".join(f"<url><loc>https://{host}/products/{i}</loc></url>" for i in range(pages))
        return f"<urlset>{locs}</urlset>"

    return fetch


def _walk(
    run: SecondRun, keep: Callable[[Candidate], bool], *, pages: int = 40, limit: int = 2000
) -> list[Candidate]:
    found = second_candidates(
        _sitemaps(pages), _sheet(4), "# none\n", lambda _h: False, random.Random(3), run
    )
    seen: list[Candidate] = []
    for candidate in found:
        assert candidate.kind == SECOND_KIND
        seen.append(candidate)
        if keep(candidate):
            run.kept["n"] += 1
        assert len(seen) < limit
    return seen


def _host(candidate: Candidate) -> str:
    return urlsplit(candidate.url).hostname or ""


def test_later_passes_revisit_only_retailers_with_a_keep_in_either_cycle() -> None:
    # shop-1 keeps in the second cycle; shop-2 kept only in the first cycle (on a subdomain).
    run = SecondRun(
        None,
        {"n": 0},
        used=lambda: ["https://shop-2.example/products/0"],
        first_kept=lambda: ["https://www.m.shop-2.example/products/0"],
    )
    seen = _walk(run, lambda c: _host(c) == "shop-1.example" and c.shop_pass == 0, pages=10)
    second = [c for c in seen if not c.shop_pass]
    later = [c for c in seen if c.shop_pass]
    assert {_host(c) for c in second} == {f"shop-{i}.example" for i in range(4)}
    assert later and {_host(c) for c in later} == {"shop-1.example", "shop-2.example"}
    # No later page repeats a page any cycle tried.
    keys = [product_key(c.url) for c in seen] + [product_key("https://shop-2.example/products/0")]
    assert len(keys) == len(set(keys))


def test_each_later_pass_gives_a_retailer_at_most_three_more_and_supply_runs_out() -> None:
    run = SecondRun(None, {"n": 0})
    seen = _walk(run, lambda c: _host(c) == "shop-0.example", pages=20)
    later = [c for c in seen if c.shop_pass and _host(c) == "shop-0.example"]
    by_pass: dict[int, int] = {}
    for candidate in later:
        by_pass[candidate.shop_pass] = by_pass.get(candidate.shop_pass, 0) + 1
    assert all(count <= 3 for count in by_pass.values())
    # Its 20 pages are all used: the second cycle took 3, each later pass 3, the last 2.
    shop0 = [c for c in seen if _host(c) == "shop-0.example"]
    assert len(shop0) == 20
    assert sorted(by_pass) == list(range(3, 3 + len(by_pass)))


def test_a_later_pass_with_no_keep_still_ends_when_no_candidate_is_left() -> None:
    # One keep in the second cycle, never again: early leave after 3 tries per pass, then the
    # pages run out and the walk ends.
    kept: set[str] = set()

    def keep(c: Candidate) -> bool:
        if _host(c) == "shop-3.example" and not kept:
            kept.add(c.url)
            return True
        return False

    seen = _walk(SecondRun(None, {"n": 0}), keep, pages=20)
    later = [c for c in seen if c.shop_pass]
    assert later and all(_host(c) == "shop-3.example" for c in later)
    counts: dict[int, int] = {}
    for candidate in later:
        counts[candidate.shop_pass] = counts.get(candidate.shop_pass, 0) + 1
    # The second cycle tried 12 of its 20 pages; then 3, 3 and the last 2.
    assert counts == {3: 3, 4: 3, 5: 2}


def test_without_a_keep_the_second_cycle_ends_as_before() -> None:
    seen = _walk(SecondRun(None, {"n": 0}), lambda _c: False, pages=10)
    assert seen and not any(c.shop_pass for c in seen)
    assert len(seen) == 4 * 3


def test_later_pages_read_every_reader_not_only_the_first_with_three() -> None:
    host = "shop-0.example"
    reads: list[str] = []

    def wide(where: str) -> list[str]:
        reads.append(where)
        return [f"https://{host}/pdp/{i}" for i in range(4)]

    used = {product_key(f"https://{host}/products/{i}") for i in range(2)}
    urls = later_pages(_sitemaps(5), host, wide, used, random.Random(0))
    assert reads == [host]
    assert sorted(urls[:3]) == [f"https://{host}/products/{i}" for i in (2, 3, 4)]
    assert sorted(urls[3:]) == [f"https://{host}/pdp/{i}" for i in range(4)]
    every = {product_key(f"https://{host}/products/{i}") for i in range(5)}
    every |= {product_key(u) for u in urls}
    try:
        later_pages(_sitemaps(5), host, wide, every, random.Random(0))
    except Reject as error:
        assert "no fresh product page" in str(error)
    else:
        raise AssertionError("an exhausted retailer must drop out")


def test_first_cycle_kept_urls_are_the_w1_shop_keeps_only() -> None:
    events: list[dict[str, Any]] = [
        {"row": "W1", "pool": "shop", "decision": "kept", "source_url": "s1", "url": "u1"},
        {"row": "W1", "pool": "shop", "decision": "rejected", "source_url": "s2"},
        {"row": "W1", "pool": W1_SECOND, "decision": "kept", "source_url": "s3"},
        {"row": "R1", "pool": "shop", "decision": "kept", "source_url": "s4"},
    ]
    assert sample.first_cycle_kept_urls(events) == ["s1", "u1"]


# The draw records the pass and replays it.


class Fake:
    def __init__(self) -> None:
        self.counted = 0

    def stream(self, family: str, rng: random.Random) -> Iterator[Candidate]:
        if family == "shop":
            return iter([Candidate("https://a.example/p/0", family)])
        return iter(
            [Candidate(f"https://b.example/p/{i}", SECOND_KIND) for i in range(3)]
            + [Candidate(f"https://b.example/q/{i}", SECOND_KIND, shop_pass=3) for i in range(80)]
        )

    def check(self, url: str) -> None:
        return None

    def capture(self, row: str, n: int, c: Candidate, rng: random.Random, **_: Any) -> Any:
        return c.url, {}

    def kept(self, task: Record) -> None:
        return None

    def count_kept(self, task: Record) -> None:
        self.counted += 1


def test_a_later_pass_event_records_its_pass_and_replays() -> None:
    log: list[Record] = []
    tasks = sample.draw(SEED, {"W1": B3["W1"]}, Fake(), write, log.append)
    assert len(tasks) == 60
    assert [e.get("shop_pass") for e in log[:5]] == [None, None, None, None, 3]
    assert all(e["pool"] == W1_SECOND for e in log[1:])
    replay = Fake()
    replayed: list[Record] = []
    again = sample.draw(SEED, {"W1": B3["W1"]}, replay, write, replayed.append, restored=log)
    assert again == tasks and not replayed and replay.counted == 60
