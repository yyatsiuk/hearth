"""The cache's connection is kept open while an `evidence` call runs (cache/kept.py)."""

import asyncio
import sqlite3
from pathlib import Path

import pytest

from hearth.cache.store import SQLiteCache
from hearth.config import EvidenceEarlySettings
from hearth.daemon.app import Service
from hearth.models import ScrapeOptions
from tests.support.fake_engine import page
from tests.unit.test_evidence_answer import TimedEngine, daemon
from tests.unit.test_evidence_before_the_search_ends import LISTS, CoreBackend

URL = "https://docs.example.com/a"
OPTIONS = ScrapeOptions()


class Opened:
    """Counts the connections a cache opens and which of them are still open."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, cache: SQLiteCache) -> None:
        self.all: list[sqlite3.Connection] = []
        connect = cache.kept._connect

        def counted() -> sqlite3.Connection:
            self.all.append(conn := connect())
            return conn

        monkeypatch.setattr(cache.kept, "_connect", counted)

    def still_open(self) -> int:
        return sum(map(_usable, self.all))


def _usable(conn: sqlite3.Connection) -> bool:
    try:
        conn.execute("SELECT 1")
    except sqlite3.ProgrammingError:
        return False
    return True


async def test_lookups_of_one_call_share_a_connection_that_ends_with_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cache = SQLiteCache(tmp_path / "cache.db")
    opened = Opened(monkeypatch, cache)
    with cache.kept.during():
        assert await cache.get(URL, OPTIONS) is None
        # A reading another connection stores meanwhile is seen by the next lookup.
        await cache.put(URL, OPTIONS, page(URL, text="# Bridge\n\nIt is 1,280 metres long."))
        with cache.kept.during():
            held = await cache.get(URL, OPTIONS)
        assert held is not None and "1,280" in held.markdown
        assert len(opened.all) == 1 and opened.still_open() == 1
    await cache.close()
    assert opened.still_open() == 0


async def test_the_connection_is_closed_when_the_last_call_ends(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cache = SQLiteCache(tmp_path / "cache.db")
    opened = Opened(monkeypatch, cache)
    with cache.kept.during():
        await cache.get(URL, OPTIONS)
    for _ in range(200):  # a worker thread closes it; a connection is used by one at a time
        if cache.kept._kept is None:
            break
        await asyncio.sleep(0.01)
    with cache._lock:
        assert opened.still_open() == 0
    before = len(opened.all)
    await cache.get(URL, OPTIONS)  # outside a call: opened and closed as before
    assert len(opened.all) > before and opened.still_open() == 0
    await cache.close()


async def test_a_connection_that_fails_is_not_used_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cache = SQLiteCache(tmp_path / "cache.db")
    opened = Opened(monkeypatch, cache)
    with cache.kept.during():
        await cache.get(URL, OPTIONS)
        opened.all[0].close()
        assert await cache.get(URL, OPTIONS) is None  # reported once, as any cache fault
        assert await cache.get(URL, OPTIONS) is None
        assert len(opened.all) == 2 and opened.still_open() == 1
    await cache.close()


@pytest.mark.slow
async def test_an_evidence_call_keeps_the_connection(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    within: list[int] = []
    made: list[Service] = []
    init = Service.__init__

    def keep(self: Service, *args: object, **kwargs: object) -> None:
        init(self, *args, **kwargs)  # type: ignore[arg-type]
        made.append(self)

    monkeypatch.setattr(Service, "__init__", keep)

    class Watching(TimedEngine):
        async def scrape(self, *args: object, **kwargs: object) -> object:  # type: ignore[override]
            within.append(made[0].cache.kept._calls)
            return await super().scrape(*args, **kwargs)  # type: ignore[arg-type]

    core = dict(zip(("duckduckgo web", "yahoo", "yandex", "naver"), LISTS.values(), strict=True))
    backend = CoreBackend(core, snippet="A reader's question and its answer.")
    call = {"cwd": str(tmp_path), "source": "mcp", "arguments": {"question": "question"}}
    async with (
        daemon(monkeypatch, Watching(), EvidenceEarlySettings(), backend) as connect,
        connect() as http,
    ):
        response = await http.post("/v1/reply/tools/evidence", json=call)
    assert response.status_code == 200, response.text
    assert within and set(within) == {1}
    assert made[0].cache.kept._calls == 0
