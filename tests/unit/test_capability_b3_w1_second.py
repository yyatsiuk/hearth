"""W1's second cycle: a new seeded walk over every retailer once the first pass ends."""

from __future__ import annotations

import random
from collections.abc import Callable, Iterator
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from evals.capability import capture_bench, sample
from evals.capability.design_b3 import B3, W1_SECOND
from evals.capability.network import Network, PoolError, Reject, Rules
from evals.capability.pools import LiveSource
from evals.capability.pools_index import Candidate
from evals.capability.shops_b3 import (
    SECOND_KIND,
    PageView,
    SecondRun,
    SpecRow,
    looks_like_product,
    second_candidates,
    second_pages,
    wide_product,
)
from evals.capability.tasks import Record

from tests.unit.test_capability_b3_r8 import write

SEED = "0123456789abcdef"


def _sheet(n: int) -> str:
    return "Retailer,Domain\n" + "\n".join(f"Shop {i},shop-{i}.example" for i in range(n))


def _sitemaps(pages: int = 20) -> Callable[[str], str]:
    def fetch(url: str) -> str:
        if not url.endswith("/sitemap.xml"):
            raise Reject("product sitemap refused")
        host = urlsplit(url).hostname
        locs = "".join(f"<url><loc>https://{host}/products/{i}</loc></url>" for i in range(pages))
        return f"<urlset>{locs}</urlset>"

    return fetch


def _walk(run: SecondRun, n: int, keep: Callable[[int, str], bool] = lambda *_: False) -> list[str]:
    found = second_candidates(
        _sitemaps(), _sheet(5), "# none\n", lambda _h: False, random.Random(3), run
    )
    seen: list[str] = []
    for i, candidate in zip(range(n), found, strict=False):
        assert candidate.kind == SECOND_KIND
        seen.append(candidate.url)
        if keep(i, candidate.url):
            run.kept["n"] += 1
    return seen


@pytest.mark.parametrize(
    "url",
    [
        "https://www.wayfair.com/furniture/pdp/sofa-w001.html",
        "https://www.nike.com/t/pegasus-41/FD2722-002",
        "https://www.oreillyauto.com/detail/brake-pads/b123",
        "https://www.qvc.com/denim-co-jeans.product.A123456.html",
        "https://www.harborfreight.com/drill-58091.html",
        "https://www.crateandbarrel.com/lounge-sofa/s123456",
    ],
)
def test_wide_product_paths_the_first_cycle_missed(url: str) -> None:
    assert wide_product(url) and not looks_like_product(url)


@pytest.mark.parametrize(
    "url",
    [
        "https://www.walmart.com/cp/electronics/3944",
        "https://www.wayfair.com/furniture/sb0/sofas-c413892.html",
        "https://www.example.com/stores/123456",
        "https://www.example.com/cart/123456",
        "https://www.example.com/about-us",
    ],
)
def test_wide_product_still_refuses_hubs_and_other_pages(url: str) -> None:
    assert not wide_product(url)


def test_every_retailer_is_walked_in_its_own_seeded_order() -> None:
    order = [urlsplit(u).hostname for u in _walk(SecondRun(None, {"n": 0}), 15)]
    hosts = list(dict.fromkeys(order))
    expected = [f"shop-{i}.example" for i in range(5)]
    random.Random(3).shuffle(expected)
    assert hosts == expected
    # No keep in three tries leaves the retailer.
    assert [order.count(h) for h in hosts] == [3] * 5


def test_a_retailer_gives_at_most_three_more_questions_in_twelve_tries() -> None:
    run = SecondRun(None, {"n": 5})
    seen = _walk(run, 13, keep=lambda i, _u: i in {0, 4, 8})
    first = urlsplit(seen[0]).hostname
    assert [urlsplit(u).hostname for u in seen[:9]] == [first] * 9
    assert urlsplit(seen[9]).hostname != first
    run = SecondRun(None, {"n": 0})
    seen = _walk(run, 13, keep=lambda i, _u: i == 0)
    assert [urlsplit(u).hostname for u in seen].count(urlsplit(seen[0]).hostname) == 12


def test_pages_the_first_cycle_drew_are_skipped_even_with_tracking_parameters() -> None:
    host = "shop-0.example"
    used = [f"https://www.{host}/products/{i}?utm_source=x" for i in range(18)]
    run = SecondRun(None, {"n": 0}, used=lambda: used)
    urls = second_pages(_sitemaps(), host, None, {*map(_key, used)})
    assert urls == [f"https://{host}/products/{i}" for i in (18, 19)]
    seen = [u for u in _walk(run, 15) if urlsplit(u).hostname == host]
    assert seen and all(u.rsplit("/", 1)[1] in {"18", "19"} for u in seen)


def _key(url: str) -> Any:
    from evals.capability.shops_b3 import product_key  # noqa: PLC0415

    return product_key(url)


def test_too_few_fresh_sitemap_pages_fall_through_to_the_wide_link_read() -> None:
    host = "shop-0.example"
    used = {_key(f"https://{host}/products/{i}") for i in range(18)}
    reads: list[str] = []

    def wide(where: str) -> list[str]:
        reads.append(where)
        if where == host:
            return [f"https://{host}/cp/shoes", "https://other.example/pdp/1"]
        return [f"https://www.{host}/pdp/{i}" for i in range(4)]

    urls = second_pages(_sitemaps(), host, wide, used)
    assert urls == [f"https://www.{host}/pdp/{i}" for i in range(4)]
    assert reads == [host, f"https://{host}/cp/shoes"]


# The draw switch.


class Fake:
    def __init__(self, first: int, second: int) -> None:
        self.lists = {
            "shop": [f"https://a.example/p/{i}" for i in range(first)],
            W1_SECOND: [f"https://b.example/p/{i}" for i in range(second)],
        }
        self.opened: list[str] = []
        self.counted = 0

    def stream(self, family: str, rng: random.Random) -> Iterator[Candidate]:
        self.opened.append(family)
        return iter([Candidate(u, family) for u in self.lists[family]])

    def check(self, url: str) -> None:
        return None

    def capture(self, row: str, n: int, c: Candidate, rng: random.Random, **_: Any) -> Any:
        if c.url.endswith(("/2", "/3", "/4")) and "a.example" in c.url:
            raise Reject("no specification row outside the url and title")
        return c.url, {}

    def kept(self, task: Record) -> None:
        return None

    def count_kept(self, task: Record) -> None:
        self.counted += 1


def test_full_w1_opens_the_second_cycle_without_an_empty_attempt() -> None:
    fake = Fake(5, 80)
    log: list[Record] = []
    tasks = sample.draw(SEED, {"W1": B3["W1"]}, fake, write, log.append)
    assert len(tasks) == 60
    assert fake.opened == ["shop", W1_SECOND]
    rows = [(e["ordinal"], e["attempt"], e["pool"], e["decision"]) for e in log[:6]]
    assert rows == [
        (1, 1, "shop", "kept"),
        (2, 1, "shop", "kept"),
        (3, 1, "shop", "rejected"),
        (3, 2, "shop", "rejected"),
        (3, 3, "shop", "rejected"),
        (3, 4, W1_SECOND, "kept"),
    ]
    replay = Fake(5, 80)
    replayed: list[Record] = []
    again = sample.draw(SEED, {"W1": B3["W1"]}, replay, write, replayed.append, restored=log)
    assert again == tasks and not replayed and replay.counted == 60


def test_a_partial_w1_plan_still_stops_at_the_end_of_the_first_cycle() -> None:
    fake = Fake(2, 5)
    with pytest.raises(PoolError, match="W1 shop exhausted before task 3"):
        sample.draw(SEED, {"W1": ("shop",) * 3}, fake, write, lambda _e: None)
    assert W1_SECOND not in fake.opened


def test_first_cycle_urls_are_the_w1_shop_events_only() -> None:
    events: list[dict[str, Any]] = [
        {"row": "W1", "pool": "shop", "source_url": "https://a.example/p/1"},
        {"row": "W1", "pool": "shop", "source_url": "https://a.example/p/2", "url": "u2"},
        {"row": "W1", "pool": "shop", "decision": "rejected"},
        {"row": "W1", "pool": W1_SECOND, "source_url": "https://b.example/p/1"},
        {"row": "R1", "pool": "shop", "source_url": "https://r.example/x"},
    ]
    assert sample.first_cycle_urls(events) == [
        "https://a.example/p/1",
        "https://a.example/p/2",
        "u2",
    ]


# The live source.


def _source(root: Path, *, cache_only: bool = False) -> LiveSource:
    return LiveSource(
        Network(root, Rules((), frozenset()), cache_only=cache_only), date(2026, 12, 13)
    )


def test_wide_reads_follow_redirects_and_keep_their_own_cache(tmp_path: Path) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    def view(url: str, **options: Any) -> PageView:
        calls.append((url, options))
        return PageView(url, "t", (), None, None, links=("https://shop.example/pdp/1",))

    first = _source(tmp_path)
    first.page_view = view
    first._w1["links"]["shop.example"] = ["https://shop.example/menu"]
    assert first._wide_links("shop.example") == ["https://shop.example/pdp/1"]
    assert calls == [("https://shop.example/", {"follow": True, "wide": True})]
    resumed = _source(tmp_path)
    resumed.page_view = view
    assert resumed._w1["links"]["shop.example"] == ["https://shop.example/menu"]
    assert resumed._wide_links("shop.example") == ["https://shop.example/pdp/1"]
    assert resumed._category_links("shop.example") == ["https://shop.example/menu"]
    assert len(calls) == 1
    replay = _source(tmp_path, cache_only=True)
    replay.page_view = view
    with pytest.raises(PoolError, match="wide shop links"):
        replay._wide_links("other.example")


def test_a_second_cycle_page_is_read_and_refreshed_wide(tmp_path: Path) -> None:
    source = _source(tmp_path)
    calls: list[dict[str, Any]] = []

    def view(url: str, **options: Any) -> PageView:
        calls.append(options)
        return PageView(url, "Coat", (SpecRow("Lining", "wool"),), "10", "USD")

    source.page_view = view
    url = "https://shop.example/p/1"
    data = source._shop_page(Candidate(url, SECOND_KIND), url, random.Random(0), {})
    assert data["answer"] == "wool"
    source._shop_page(Candidate(url), url, random.Random(0), {})
    assert calls == [{"wide": True}, {}]


def test_the_second_cycle_stream_skips_the_journal_s_pages(tmp_path: Path) -> None:
    source = _source(tmp_path)
    source._sheet = lambda: _sheet(1)  # type: ignore[method-assign]
    source._sitemap = _sitemaps(5)  # type: ignore[method-assign]
    source.shop_used = lambda: [f"https://shop-0.example/products/{i}" for i in range(2)]
    urls = [c.url for c in source.stream(W1_SECOND, random.Random(0))]
    assert sorted(urls) == [f"https://shop-0.example/products/{i}" for i in (2, 3, 4)]


# The gold window script.


def test_only_a_wide_read_opens_more_sections_and_runs_the_wide_extractor() -> None:
    wide = capture_bench.read_script("https://shop.example/p/1", 7, wide=True)
    plain = capture_bench.read_script("https://shop.example/p/1", 7)
    assert "var WIDE = true;" in wide and "var WIDE = true;" not in plain
    assert "aria-selected" in wide and "aria-selected" not in plain
    assert capture_bench._JS_WIDE != capture_bench._JS
    seen: list[str] = []

    def run(script: str) -> str:
        seen.append(script)
        if script == capture_bench.find_gold():
            return '{"window":7}'
        return '{"url":"https://shop.example/p/1","title":"t","specs":[]}'

    capture_bench._FOUND.clear()
    capture_bench.read_page("https://shop.example/p/1", run, wide=True)
    assert "var WIDE = true;" in seen[-1]
    capture_bench._FOUND.clear()
