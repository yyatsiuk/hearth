"""A table export belongs to its producer until the reader can take it."""

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from hearth.config import hearth_home
from hearth.engine import table_read
from hearth.read_focus import Export, Focus


@pytest.mark.parametrize(
    ("outcome", "error"),
    [
        ("malformed", json.JSONDecodeError),
        ("failed", OSError),
        ("cancelled", asyncio.CancelledError),
    ],
    ids=["malformed", "failed", "cancelled"],
)
async def test_failed_export_discards_partial_rows(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, outcome: str, error: type[BaseException]
) -> None:
    written = asyncio.Event()

    async def worker(*args: object, export: tuple[str, str]) -> str:
        await asyncio.to_thread(Path(export[0]).write_text, "item,count\napple,3\n")
        written.set()
        if outcome == "cancelled":
            await asyncio.Future[None]()
        if outcome == "failed":
            raise OSError("worker failed")
        return "invalid JSON"

    monkeypatch.setattr(table_read, "_worker", worker)
    task = asyncio.create_task(
        table_read.export_rows_to_file(tmp_path / "input", "utf-8", Export("", "csv"), 30)
    )
    await asyncio.wait_for(written.wait(), timeout=5)
    if outcome == "cancelled":
        task.cancel()
    with pytest.raises(error):
        await task
    assert not list((hearth_home() / "run" / "exports").iterdir())


async def test_worker_that_exits_before_memory_monitor_returns_its_output(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    spawn = asyncio.create_subprocess_exec

    async def already_exited(*args: object, **kwargs: Any) -> asyncio.subprocess.Process:
        child = await spawn(sys.executable, "-c", "print('completed')", **kwargs)
        assert await child.wait() == 0
        return child

    monkeypatch.setattr(asyncio, "create_subprocess_exec", already_exited)
    deadline = asyncio.get_running_loop().time() + 5
    result = await table_read._worker(tmp_path / "input", Focus("", 100), "utf-8", deadline)
    assert result == "completed\n"
