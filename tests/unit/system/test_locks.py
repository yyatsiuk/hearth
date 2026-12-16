import subprocess
import sys
from pathlib import Path

import pytest

from hearth.system.locks import directory_lock, lock, try_lock, unlock


def test_a_second_open_of_the_file_conflicts_until_release(tmp_path: Path) -> None:
    path = tmp_path / "lock"
    with path.open("wb") as first, path.open("rb") as second:
        assert try_lock(first)
        assert not try_lock(second)
        assert not try_lock(second, shared=True)
        unlock(first)
        assert try_lock(second, shared=True)
        assert try_lock(first, shared=True)
        assert not try_lock(first)
    with path.open("wb") as third:  # closing released both
        assert try_lock(third)


def test_a_locked_file_stays_readable_and_writable(tmp_path: Path) -> None:
    path = tmp_path / "record"
    with path.open("wb") as owner:
        lock(owner)
        path.write_bytes(b"kept")
        assert path.read_bytes() == b"kept"


@pytest.mark.slow
def test_a_killed_process_releases_its_locks(tmp_path: Path) -> None:
    script = """
import sys
from pathlib import Path
from hearth.system.locks import directory_lock, lock
owner = Path(sys.argv[1], "lock").open("wb")
lock(owner)
with directory_lock(Path(sys.argv[1])):
    print("held", flush=True)
    sys.stdin.read()
"""
    with subprocess.Popen(
        [sys.executable, "-c", script, str(tmp_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as process:
        assert process.stdout is not None
        assert process.stdout.readline().strip() == b"held"
        with (tmp_path / "lock").open("rb") as other:
            assert not try_lock(other, shared=True)
            process.kill()
            process.wait(10)
            lock(other)
    with directory_lock(tmp_path):
        pass
