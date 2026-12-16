import asyncio
import json
import sys
import time
from pathlib import Path

import psutil
import pytest

from hearth import worker_process
from hearth.worker_process import scratch_directory, worker_output

_LEADER = (
    "import json, subprocess, sys, time\n"
    "helper = subprocess.Popen(\n"
    "    [sys.executable, '-c', 'import time; time.sleep(60)'],\n"
    "    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
    "open(sys.argv[1], 'w').write(json.dumps(helper.pid))\n"
    "time.sleep(60)\n"
)


def _wait_for(marker: Path) -> None:
    deadline = time.monotonic() + 15
    while not (marker.is_file() and marker.stat().st_size) and time.monotonic() < deadline:
        time.sleep(0.02)


def _gone(pid: int) -> bool:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            if psutil.Process(pid).status() == psutil.STATUS_ZOMBIE:
                return True
        except psutil.NoSuchProcess:
            return True
        time.sleep(0.02)
    return False


async def test_without_process_groups_cancelling_ends_the_workers_helpers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Windows has no groups to signal: the worker and what it started must both end.
    monkeypatch.setattr(worker_process, "_has_groups", lambda: False)
    marker = tmp_path / "helper.json"
    task = asyncio.create_task(
        worker_output(sys.executable, "-c", _LEADER, str(marker), own_group=True)
    )
    await asyncio.to_thread(_wait_for, marker)
    helper = psutil.Process(json.loads(marker.read_text(encoding="utf-8")))
    assert helper.is_running()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert _gone(helper.pid)


async def test_without_process_groups_the_output_is_still_returned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(worker_process, "_has_groups", lambda: False)
    code, output = await worker_output(
        sys.executable,
        "-c",
        "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read().upper())",
        payload=b"abc",
        own_group=True,
    )
    assert (code, output) == (0, b"ABC")


def test_scratch_directory_is_removed_on_exit(tmp_path: Path) -> None:
    with scratch_directory(tmp_path) as path:
        (path / "input").write_bytes(b"x")
        assert path.parent == tmp_path
    assert not path.exists()


def test_a_file_that_stays_held_does_not_fail_a_finished_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def held(_path: Path) -> None:
        raise PermissionError("in use by another process")

    monkeypatch.setattr(worker_process, "remove_tree", held)
    with scratch_directory(tmp_path) as path:
        pass
    assert path.exists()
