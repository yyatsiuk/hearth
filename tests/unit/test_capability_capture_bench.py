"""The gold window is shared by draws run in parallel processes."""

import subprocess
import sys
from pathlib import Path

from evals.capability.capture_bench import window_lock

PROBE = """
import fcntl, sys
handle = open(sys.argv[1], "a")
try:
    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    print("free")
except BlockingIOError:
    print("held")
"""


def _probe(lock: Path) -> str:
    done = subprocess.run(
        [sys.executable, "-c", PROBE, str(lock)], check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


def test_window_lock_excludes_a_second_process(tmp_path: Path) -> None:
    lock = tmp_path / "gold.lock"
    with window_lock(lock):
        inside = _probe(lock)
    assert (inside, _probe(lock)) == ("held", "free")
