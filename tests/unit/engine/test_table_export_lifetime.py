"""A table export belongs to its producer until the reader can take it."""

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from hearth.config import hearth_home
from hearth.engine.table import read as table_read
from hearth.reading.focus import Export, Focus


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

    async def worker(*args: object, export: tuple[str, str], **_: object) -> str:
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


@pytest.mark.parametrize("exit_code", [0, 1])
async def test_worker_that_exits_before_memory_monitor_preserves_exit_status(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, exit_code: int
) -> None:
    spawn = asyncio.create_subprocess_exec

    async def already_exited(*args: object, **kwargs: Any) -> asyncio.subprocess.Process:
        # Bytes, as the real worker writes them: Windows would print "\r\n".
        code = f"import sys; sys.stdout.buffer.write(b'completed'); sys.exit({exit_code})"
        child = await spawn(sys.executable, "-c", code, **kwargs)
        assert await child.wait() == exit_code
        return child

    monkeypatch.setattr(asyncio, "create_subprocess_exec", already_exited)
    deadline = asyncio.get_running_loop().time() + 5
    read = table_read._worker(tmp_path / "input", Focus("", 100), "utf-8", deadline)
    if exit_code:
        with pytest.raises(ValueError, match="Table is unreadable or exceeds the parser limits"):
            await read
    else:
        assert await read == "completed"
