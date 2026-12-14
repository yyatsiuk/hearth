"""W3's walled reserve: opens only after the original walled list ends, and freezes once."""

import hashlib
import random
from collections.abc import Iterator
from typing import Any

import pytest
from evals.capability import sample
from evals.capability.design_b3 import B3, W3_RESERVE
from evals.capability.network import PoolError, Reject
from evals.capability.pools_index import Candidate
from evals.capability.tasks import Record

from tests.unit.test_capability_b3_r8 import WHEN, source, write

SEED = "0123456789abcdef"


def article(host: str, slug: str) -> str:
    return f"https://www.{host}/2026/01/{slug}"


def test_reserve_takes_only_new_subscription_articles_and_freezes_once(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    live = source(tmp_path)
    monkeypatch.setattr(type(live.index), "tranco", lambda self: [])
    shared = [{"url": article("nytimes.com", "a")}, {"url": "https://example.com/x/y"}]
    reserve = [
        {"url": article("nytimes.com", "a")},
        {"url": article("nytimes.com", "b")},
        {"url": article("wsj.com", "c")},
        {"url": "https://example.com/2026/01/d"},
        {"url": "https://www.nytimes.com/"},
    ]
    queries: list[str] = []

    def query(url: str, **params: Any) -> Record:
        queries.append(params["numericFilters"])
        hits = shared if params["numericFilters"].startswith("points>=200,") else reserve
        return {"nbHits": len(hits), "hits": hits}

    monkeypatch.setattr(live.index, "api", query)
    order = [c.url for c in live.stream(W3_RESERVE, random.Random(2))]
    expected = sorted([article("nytimes.com", "b"), article("wsj.com", "c")])
    random.Random(2).shuffle(expected)
    assert order == expected
    end = int(WHEN.timestamp())
    assert queries[-1] == f"points>=100,created_at_i>={end - 365 * 86400},created_at_i<{end}"
    name = f"{W3_RESERVE}.json"
    path = live.freeze.folder / name
    assert live.freeze.record()[name] == hashlib.sha256(path.read_bytes()).hexdigest()
    resumed = source(tmp_path)
    monkeypatch.setattr(resumed.index, "api", lambda *a, **kw: pytest.fail("refetched reserve"))
    assert [c.url for c in resumed.stream(W3_RESERVE, random.Random(2))] == order
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(PoolError, match="digest"):
        list(resumed.stream(W3_RESERVE, random.Random(2)))


class Fake:
    def __init__(self, walled: list[str], extra: list[str]) -> None:
        self.lists = {
            "missing": [f"https://gone{i}.example/x" for i in range(10)],
            "walled": walled,
            W3_RESERVE: extra,
        }
        self.opened: list[str] = []

    def stream(self, family: str, rng: random.Random) -> Iterator[Candidate]:
        self.opened.append(family)
        return iter([Candidate(u, family) for u in self.lists[family]])

    def check(self, url: str) -> None:
        return None

    def capture(self, row: str, n: int, c: Candidate, rng: random.Random, **_: Any) -> Any:
        if c.url in self.lists["walled"][2:]:
            raise Reject("not a login or paywall")
        return c.url, {}

    def kept(self, task: Record) -> None:
        return None


def test_full_w3_opens_the_reserve_after_the_walled_list_without_an_empty_attempt() -> None:
    walled = [article("ft.com", str(i)) for i in range(5)]
    extra = [article("ft.com", f"r{i}") for i in range(8)]
    fake = Fake(walled, extra)
    log: list[Record] = []
    tasks = sample.draw(SEED, {"W3": B3["W3"]}, fake, write, log.append)
    assert len(tasks) == 20
    assert fake.opened == ["missing", "walled", W3_RESERVE]
    rows = [(e["ordinal"], e["attempt"], e["pool"], e["decision"]) for e in log[10:]]
    assert rows[:6] == [
        (11, 1, "walled", "kept"),
        (12, 1, "walled", "kept"),
        (13, 1, "walled", "rejected"),
        (13, 2, "walled", "rejected"),
        (13, 3, "walled", "rejected"),
        (13, 4, W3_RESERVE, "kept"),
    ]
    replayed: list[Record] = []
    assert sample.draw(SEED, {"W3": B3["W3"]}, fake, write, replayed.append, restored=log) == tasks
    assert not replayed


def test_a_partial_w3_plan_still_stops_at_the_end_of_the_walled_list() -> None:
    fake = Fake([article("ft.com", str(i)) for i in range(3)], [article("ft.com", "r")])
    with pytest.raises(PoolError, match="W3 walled exhausted before task 3"):
        sample.draw(SEED, {"W3": ("walled",) * 3}, fake, write, lambda _e: None)
    assert W3_RESERVE not in fake.opened
