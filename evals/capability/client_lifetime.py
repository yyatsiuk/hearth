"""A live reading client holds its batch lock even if the runner is killed."""

import fcntl
import os
import sys
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path


@contextmanager
def guarded(argv: list[str], batch: Path | None) -> Iterator[tuple[list[str], tuple[int, ...]]]:
    with ExitStack() as stack:
        reader, writer = os.pipe()
        stack.callback(os.close, reader)
        stack.callback(os.close, writer)
        descriptors = [reader]
        if batch is not None:
            lock = stack.enter_context((batch / ".client.lock").open("a"))
            fcntl.flock(lock, fcntl.LOCK_EX)
            descriptors.append(lock.fileno())
        guard = str(Path(__file__).with_name("client_guard.py"))
        yield [sys.executable, "-I", guard, str(reader), *argv], tuple(descriptors)


def await_client_exit(batch: Path) -> None:
    # After a crash the watchdog still holds this lock until it kills its client group.
    with (batch / ".client.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
