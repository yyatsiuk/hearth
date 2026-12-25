"""Pages of a long PDF laid out by several processes and handed back in the file's order.

A page's layout depends only on that page and its bookmarks, and is nearly all the work of a
long text PDF: 4.6-5.5 s of 5.8-6.0 s for 348 and 413 pages, 1.5-1.9 s with four copies of the
parser (2026-12-24). Whatever a copy cannot give, because it failed, was killed or met a page it
leaves to the parser, the parser reads itself, exactly as it does without copies.
"""

import logging
import os
import pickle
import select
import signal
import sys
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

_MIN_PAGES = 40  # A shorter file is parsed in about half a second.
_COPIES = 4  # Six were no faster than four on a Mac with 6 fast and 6 slow cores.
_CPU_QUOTA = Path("/sys/fs/cgroup/cpu.max")  # A container's "quota period", or "max period".
_LENGTH = 8  # Bytes that give the size of the page that follows.

# One page laid out, or None when the parser must read that page itself.
Layout = Callable[[int], Any]


class Late(Exception):
    """The time ran out before a copy had its page ready."""


class SideBySide:
    """The pages the copies lay out: copy `i` of `n` takes every n-th page from the i-th on."""

    def __init__(self, window: range, streams: Sequence[int]) -> None:
        self._window = window
        self._streams = streams

    def page(self, number: int, stop_at: float) -> Any:
        """The page, or None when the caller must read it. Ask for every page once, in order."""
        stream = self._streams[(number - self._window.start) % len(self._streams)]
        size = _exactly(stream, _LENGTH, stop_at)
        body = size and _exactly(stream, int.from_bytes(size), stop_at)
        if not body:
            return None  # That copy ended early: its later pages are missing too.
        return pickle.loads(body)  # noqa: S301 - written by a copy of this very process


def _exactly(stream: int, size: int, stop_at: float) -> bytes | None:
    """`size` bytes, or None when the stream ends before them."""
    data = bytearray()
    while len(data) < size:
        if not select.select([stream], [], [], max(0.0, stop_at - time.monotonic()))[0]:
            raise Late
        part = os.read(stream, size - len(data))
        if not part:
            return None
        data += part
    return bytes(data)


def _cores() -> int:
    """The cores this process may use, which can be fewer than the machine has."""
    if sys.platform != "linux":
        return os.cpu_count() or 1
    count = len(os.sched_getaffinity(0))
    try:
        quota, period = _CPU_QUOTA.read_text(encoding="utf-8").split()
        return min(count, int(quota) // int(period))
    except (OSError, ValueError):  # No quota.
        return count


def share(others: int) -> int:
    """This parser's part of the cores beside `others` more; one core stays free for hearth."""
    return (_cores() - 1) // (others + 1)


def copies(pages: int, others: int) -> int:
    """How many copies to start for this many pages. One core stays free for the rest of hearth;
    `others` more parsers, already running, get as large a share of the rest."""
    # Windows cannot copy a running process, and a copy of a threaded one can deadlock.
    if sys.platform == "win32" or pages < _MIN_PAGES or threading.active_count() > 1:
        return 0
    count = min(_COPIES, share(others))
    return count if count > 1 else 0


@contextmanager
def side_by_side(
    window: range, layout: Layout, stop_at: float, count: int
) -> Iterator[SideBySide | None]:
    """`count` copies of this process laying out the window; None when there are none."""
    if sys.platform == "win32" or count < 2:
        yield None
        return
    streams: list[int] = []
    children: list[int] = []
    try:
        for first in range(count):
            read_end, write_end = os.pipe()
            streams.append(read_end)
            try:
                child = os.fork()
            except OSError:  # No room for another process: the parser reads the pages itself.
                os.close(write_end)
                break
            if child == 0:
                _copy(window[first::count], layout, streams, write_end, stop_at)
            children.append(child)
            os.close(write_end)
        yield SideBySide(window, streams) if len(children) == count else None
    finally:
        for stream in streams:
            os.close(stream)
        for child in children:
            os.kill(child, signal.SIGKILL)
        for child in children:
            os.waitpid(child, 0)


def _copy(
    pages: range, layout: Layout, streams: Sequence[int], write_end: int, stop_at: float
) -> None:
    """Runs in the copy and never returns: its pages go out until one fails or nobody reads."""
    if sys.platform == "win32":
        raise NotImplementedError("Windows cannot copy a process")
    try:
        # The parser can be killed at its deadline without a word to its copies. The system
        # then ends each of them, also one that hangs inside PDFium.
        signal.signal(signal.SIGALRM, signal.SIG_DFL)
        signal.setitimer(signal.ITIMER_REAL, max(0.1, stop_at - time.monotonic()) + 1)
        logging.disable(logging.CRITICAL)  # The parser meets the same fault and reports it once.
        for stream in streams:
            os.close(stream)
        with open(write_end, "wb") as out:
            for number in pages:
                body = pickle.dumps(layout(number), protocol=pickle.HIGHEST_PROTOCOL)
                out.write(len(body).to_bytes(_LENGTH) + body)
                out.flush()
    except BaseException:  # noqa: S110 - the parser reads the page and raises it properly
        pass
    finally:
        os._exit(0)
