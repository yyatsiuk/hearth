import asyncio
import json
import logging
import os
import stat
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from hearth.reading import journal
from tests.support.fake_engine import page
from tests.support.platform import needs_symlinks, posix_modes


def test_retention_on_start_and_next_day(tmp_path: Path) -> None:
    folder = tmp_path / "logs" / "reads"
    folder.mkdir(parents=True)
    today = date(2026, 12, 1)
    days = [today - timedelta(days=n) for n in (90, 89, 88)]
    files = [folder / f"reads-{day}.jsonl" for day in days]
    for path in files:
        path.touch()
    unrelated = folder / "reads-20000101.jsonl"
    unrelated.touch()
    writer = journal.ReadJournal(folder)
    writer.prune(today)
    assert [path.exists() for path in files] == [False, True, True]
    writer.prune(today + timedelta(days=1))
    assert [path.exists() for path in files] == [False, False, True]
    assert unrelated.exists()


@posix_modes
@needs_symlinks
def test_append_is_private_and_write_failure_logged_once(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    folder = tmp_path / "logs" / "reads"
    writer = journal.ReadJournal(folder)
    start = datetime.now(UTC)
    caller = journal.Caller(writer, "cli", "scrape", None, 0)
    caller.append(start, 1, {"results": 0, "status": "empty"})
    path = folder / f"reads-{start.date()}.jsonl"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    secret = tmp_path / "elsewhere"
    secret.write_text("unchanged", encoding="utf-8")
    path.unlink()
    path.symlink_to(secret)
    with caplog.at_level(logging.WARNING):
        for _ in range(2):
            caller.append(start, 1, {"results": 0, "status": "empty"})
    assert secret.read_text(encoding="utf-8") == "unchanged"
    assert sum("read_journal_unavailable" in str(r.msg) for r in caplog.records) == 1


def test_peer_process_start_must_predate_connection() -> None:
    assert journal.client_chain(None, 0) == []
    assert journal.client_chain(os.getpid(), 1) == []
    chain = journal.client_chain(os.getpid(), datetime.now(UTC).timestamp())
    assert 1 <= len(chain) <= 4
    assert chain[0]["pid"] == os.getpid()
    assert all(set(p) == {"pid", "start", "name"} for p in chain)


async def test_read_finishes_while_the_disk_write_is_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = journal.ReadJournal(tmp_path / "logs" / "reads")
    release = threading.Event()
    waiting = threading.Event()
    original = writer.write

    def blocked(day: date, row: dict[str, object]) -> None:
        waiting.set()
        assert release.wait(5)
        original(day, row)

    monkeypatch.setattr(writer, "write", blocked)
    caller = journal.Caller(writer, "mcp", "scrape", None, 0)
    token = journal._caller.set(caller)
    try:
        url = "https://example-forum.com/fixture"
        doc = page(url)
        with journal.page_read(url) as reading:
            assert reading.returned(doc) is doc
        assert await asyncio.to_thread(waiting.wait, 2)
        assert not writer.folder.exists()
    finally:
        release.set()
        await writer.drain()
        journal._caller.reset(token)
    assert len(next(writer.folder.glob("*.jsonl")).read_text(encoding="utf-8").splitlines()) == 1


def test_first_daily_file_can_be_created_by_parallel_writers(tmp_path: Path) -> None:
    writers = 6
    barrier = threading.Barrier(writers)
    folder = tmp_path / "logs" / "reads"
    today = datetime.now(UTC).date()

    def append(index: int) -> None:
        journal_writer = journal.ReadJournal(folder)
        barrier.wait(timeout=5)
        journal_writer.write(today, {"sequence": index})

    with ThreadPoolExecutor(writers) as pool:
        list(pool.map(append, range(writers)))
    lines = (folder / f"reads-{today}.jsonl").read_text(encoding="utf-8").splitlines()
    assert sorted(json.loads(line)["sequence"] for line in lines) == list(range(writers))
