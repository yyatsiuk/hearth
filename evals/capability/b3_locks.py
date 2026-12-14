"""Coordinate attempts across B3 batches on this machine, outside the agent timer."""

import hashlib
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from pathlib import Path

from evals.capability.b3_plan import BenchTask
from evals.capability.capture_bench import window_lock
from evals.capability.commands import CONNECTED_HEARTH
from evals.capability.invalid import PAUSE
from evals.capability.shops_b3 import host_key
from evals.capability.telemetry import host


@contextmanager
def attempt_slot(task: BenchTask, arm: str) -> Iterator[None]:
    root = Path.home() / ".hearth-bench" / "capability"
    chrome = Path(os.environ.get("CAPBENCH_CHROME_LOCK", root / "chrome-arms.lock"))
    pacing = Path(os.environ.get("CAPBENCH_PACING_DIR", root / "hosts"))
    # T1 hides the URL from the agent. Older task files have only a question.
    name = host_key(host(task.url) or host(task.question) or "unknown")
    stamp = pacing / hashlib.sha256(name.encode("idna")).hexdigest()
    uses_chrome = arm in CONNECTED_HEARTH or arm == "cc_playwright_ext"
    # Keep the same inode through the wait, the entire attempt and its end timestamp.
    # A runner killed mid-attempt leaves "running": wait a full interval on recovery.
    with window_lock(stamp):
        last = stamp.read_text()
        if last:
            wait = PAUSE if last == "running" else float(last) + PAUSE - time.time()
            if wait > 0:
                time.sleep(wait)
        with window_lock(chrome) if uses_chrome else nullcontext():
            stamp.write_text("running")
            try:
                yield
            finally:
                stamp.write_text(str(time.time()))
