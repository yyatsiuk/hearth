"""A worker keeps its source inode through eviction. Old or expired bytes miss the cache."""

import os
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hearth.config import CacheSettings
from hearth.engine.table.store import TableSource, TableStore
from hearth.models import ScrapeOptions
from tests.support.platform import posix_only


def source(url: str, age: float = 0) -> TableSource:
    return TableSource(
        final_url=url,
        hops=(url,),
        fetched_at=datetime.fromtimestamp(time.time() - age, UTC),
        encoding="utf-8",
        kind="text",
    )


@posix_only
async def test_evict_oldest_without_invalidating_a_running_worker(tmp_path: Path) -> None:
    settings = CacheSettings(max_bytes=160 * 1024)
    urls = [f"https://data.example/{n}.csv" for n in range(3)]
    stores = [TableStore(url, settings) for url in urls]
    path = tmp_path / "input"
    for n in range(2):
        path.write_bytes(bytes([n]) * 65536)
        await stores[n].publish(path, source(urls[n]))
        path.unlink()
    os.utime(stores[0].entry, (100, 100))
    opened = tmp_path / "opened"
    assert await stores[0].pin(opened, ScrapeOptions(), time.time())
    path.write_bytes(b"x" * 65536)
    await stores[2].publish(path, source(urls[2]))
    assert not stores[0].entry.exists() and opened.read_bytes() == bytes(65536)
    assert all(store.entry.exists() for store in stores[1:])
    stats = (p.stat() for p in stores[0].root.glob("*/*"))
    kept = sum(max(s.st_size, s.st_blocks * 512) for s in stats)
    assert kept <= settings.max_bytes


@pytest.mark.parametrize(("ttl", "max_age"), [(5, None), (100, 5)])
async def test_caller_age_and_stored_file_expiry_limit_reuse(
    tmp_path: Path, ttl: int, max_age: int | None
) -> None:
    url = "https://data.example/readings.csv"
    path = tmp_path / "source"
    path.write_bytes(b"some data")
    await TableStore(url, CacheSettings(ttl_file_s=ttl)).publish(path, source(url, age=10))
    reopened = TableStore(url, CacheSettings(ttl_file_s=100))
    assert (
        await reopened.pin(tmp_path / "opened", ScrapeOptions(max_age_s=max_age), time.time())
        is None
    )


async def test_missing_cached_body_is_a_download_miss(tmp_path: Path) -> None:
    url = "https://data.example/readings.csv"
    store = TableStore(url, CacheSettings())
    path = tmp_path / "source"
    path.write_bytes(b"site,rate\nElm,27")
    await store.publish(path, source(url))
    (store.entry / "body").unlink()
    assert await store.pin(tmp_path / "opened", ScrapeOptions(), time.time()) is None
    assert not store.entry.exists()
