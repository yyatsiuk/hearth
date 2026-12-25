"""Helper processes that recognise the scanned pages a long read needs next.

Threads in one process did not speed Apple's recognition up; two processes took 43% fewer
seconds a page and three 55% (2026-12-24, 36 pages, same text). The parser goes on recognising
pages itself. The helpers are fresh processes, not copies: Apple's frameworks are not safe in a
copied one. They end with the parser, however it ends. A page a helper cannot give is left to
the parser, which reads it, or fails on it, exactly as it does without helpers.
"""

import json
import logging
import os
import queue
import select
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from contextlib import suppress
from pathlib import Path

from hearth.config.child import child_context
from hearth.engine.pdf import ocr as pdf_ocr
from hearth.engine.pdf.recognised import (
    KeptPages,
    Recognised,
    packed,
    recognise_page,
    unpacked,
)
from hearth.engine.pdf.side_by_side import Late, share
from hearth.engine.pdf.source import Rejected, opened, sample_raster
from hearth.raw_resource import RawResource
from hearth.system.spawn import python_executable

HANDS = 2  # Helpers beside the parser.
AFTER = 3  # Scanned pages in a row that make a scan; a shorter one never waits for a helper.
_MIN_LEFT = 8  # With fewer pages to come a helper is hardly ready before the read ends.
_IN_LINE = 2  # Pages a helper has at once: one in work and the next, so that it never waits.
_READY_S = 10.0  # The longest a new helper's engine may take to answer.
_MIN_MEMORY = 4e9  # Bytes; with less, a machine or container gets no helper.
_CGROUPS = Path("/sys/fs/cgroup")  # Linux: the limits of containers and services.
_OWN_CGROUP = Path("/proc/self/cgroup")  # Lines of "number:controllers:/path".
_THREADS = "OMP_THREAD_LIMIT"  # Tesseract's threads; Vision does not look at it.
logger = logging.getLogger(__name__)


def helpers(pages_left: int, others: int) -> int:
    """How many to start. `others` more PDFs being read share the machine's cores."""
    if pages_left < _MIN_LEFT or _memory() < _MIN_MEMORY:
        return 0
    return min(HANDS, share(others))


def _memory() -> int:
    """The machine's memory in bytes, or the smallest limit set on this process or above it."""
    if sys.platform == "win32":
        return 0  # So no helper: Windows can neither ask this nor end a helper with its program.
    least = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    for limit in _limits():
        with suppress(OSError, ValueError):  # No such file, or "max".
            least = min(least, int(limit.read_text(encoding="utf-8")))
    return least


def _limits() -> Iterator[Path]:
    """Files that can hold a limit, for both versions of cgroups. A container can see the
    path its host gave it without having that folder, so the top folder is always asked."""
    places = [(_CGROUPS, "memory.max", "/"), (_CGROUPS / "memory", "memory.limit_in_bytes", "/")]
    with suppress(OSError):
        for line in _OWN_CGROUP.read_text(encoding="utf-8").splitlines():
            _, controllers, path = line.split(":", 2)
            if not controllers:
                places.append((*places[0][:2], path))
            elif "memory" in controllers.split(","):
                places.append((*places[1][:2], path))
    for top, name, path in places:
        own = top / path.lstrip("/")
        yield from (folder / name for folder in (own, *own.parents) if folder.is_relative_to(top))


class _Hand:
    """One helper process and the pages it was given."""

    def __init__(self, source: Path, stop_at: float) -> None:
        stop = time.time() + stop_at - time.monotonic()
        self.process = subprocess.Popen(  # noqa: S603 - fixed interpreter/module, own path
            command(source, stop),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            process_group=0,  # With the program it runs on Linux, to end both at once.
            **child_context(),
        )
        assert self.process.stdin and self.process.stdout
        self.stdin, self.stdout = self.process.stdin, self.process.stdout
        self.ready = False
        self.pages: list[int] = []
        self._part = b""

    def give(self, number: int, stop_at: float) -> None:
        self.pages.append(number)
        until = time.time() + stop_at - time.monotonic()
        self.stdin.write(f"{number} {until}\n".encode())
        self.stdin.flush()

    def answers(self) -> list[str] | None:
        """The lines that have come, or None when the process has ended. Call when readable."""
        data = os.read(self.stdout.fileno(), 1 << 20)
        *lines, self._part = (self._part + data).split(b"\n")
        return [line.decode() for line in lines] if data else None

    def end(self) -> None:
        _end_group(self.process.pid)
        self.process.wait()
        self.stdout.close()
        try:
            self.stdin.close()
        except OSError:  # What was still to be sent has no reader.
            logger.debug("A recognition helper ended before its last page was sent")


def _end_group(leader: int) -> None:
    """End a helper and what it started. Its number is its own until it has been waited for."""
    if sys.platform != "win32":
        with suppress(ProcessLookupError, PermissionError):  # macOS: only a dead process is left.
            os.killpg(leader, signal.SIGKILL)


def command(source: Path, stop: float) -> list[str]:
    return [python_executable(), "-P", "-m", "hearth.engine.pdf.hands", str(source), str(stop)]


class Hands:
    """Recognised pages of `line`, which holds ascending page numbers, ahead of the parser."""

    def __init__(
        self,
        source: Path,
        line: Iterable[int],
        count: int,
        stop_at: float,
        kept: KeptPages,
        here: Callable[[int, float], Recognised | None],
    ) -> None:
        self._line = deque(line)
        self._kept = kept
        self._here = here  # Recognises a page in this process.
        self._done: dict[int, Recognised | None] = {}  # None is left to the parser.
        self._most = 2 * _IN_LINE * (count + 1)  # Pages ahead of the parser.
        self._mixed = False  # A page with text of its own was met: no guessing ahead here.
        self._hands: list[_Hand] = []
        # One thread for each recognition, here and in the helpers, which inherit it: side by
        # side they would fight over the cores (3.36 s a page for 3.81, same text, 2026-12-24).
        self._threads = os.environ.get(_THREADS)
        os.environ[_THREADS] = "1"
        try:
            for _ in range(count):
                self._hands.append(_Hand(source, stop_at))
        except OSError as exc:  # No room for another process.
            logger.debug("Could not start a recognition helper: %s", type(exc).__name__)
        if not self._hands:
            self._alone()

    def page(self, number: int, stop_at: float) -> Recognised | None:
        """The page, or None when the parser must recognise it. Raises Late out of time."""
        for passed in [n for n in self._done if n < number]:
            del self._done[passed]
        while self._line and self._line[0] <= number:
            self._line.popleft()
        while True:
            self._collect(0)
            self._hand_out(stop_at)
            if number in self._done:
                return self._done.pop(number)
            if not any(number in hand.pages for hand in self._hands):
                return None
            # A helper has it. Meanwhile this process takes the next page nobody has.
            if not self._mixed and (ahead := self._next()) is not None:
                self._done[ahead] = self._ahead(ahead, stop_at)
            elif not self._collect(stop_at - time.monotonic()):
                raise Late

    def close(self) -> None:
        for hand in self._hands:
            hand.end()
        self._hands = []
        self._alone()

    def _alone(self) -> None:
        """No helper is left: the parser's recognition may use every core again."""
        if self._threads is None:
            os.environ.pop(_THREADS, None)
        else:
            os.environ[_THREADS] = self._threads

    def _ahead(self, number: int, stop_at: float) -> Recognised | None:
        try:
            return self._here(number, stop_at)
        except Exception as exc:
            # The parser meets the fault in the file's order, if it gets that far.
            logger.debug("A page could not be recognised ahead: %s", type(exc).__name__)
            return None

    def _next(self) -> int | None:
        """The next page nobody has, unless enough are under way."""
        while self._line:
            if len(self._done) + sum(len(hand.pages) for hand in self._hands) >= self._most:
                return None
            number = self._line.popleft()
            if (page := self._kept.load(number)) is None:
                return number
            self._done[number] = page
        return None

    def _hand_out(self, stop_at: float) -> None:
        for in_line in range(1, _IN_LINE + 1):
            for hand in [h for h in self._hands if h.ready and len(h.pages) < in_line]:
                if (number := self._next()) is None:
                    return
                try:
                    hand.give(number, stop_at)
                except OSError:
                    self._gone(hand)

    def _collect(self, seconds: float) -> bool:
        """Take what the helpers have finished; False when nothing came in the time."""
        streams = {hand.stdout.fileno(): hand for hand in self._hands}
        came = select.select(list(streams), [], [], max(0.0, seconds))[0] if streams else []
        for stream in came:
            hand = streams[stream]
            if (lines := hand.answers()) is None:
                self._gone(hand)
                continue
            for line in lines:
                if hand.ready:
                    self._take(hand, line)
                hand.ready = True  # Its first line says that its engine works.
        return bool(came)

    def _take(self, hand: _Hand, line: str) -> None:
        number, state, data = json.loads(line)
        hand.pages.remove(number)
        self._mixed = self._mixed or state == "text"
        self._done[number] = page = unpacked(data)
        if page:
            self._kept.save(number, page)

    def _gone(self, hand: _Hand) -> None:
        """A helper ended: the pages it had go back to the front of the line."""
        self._hands.remove(hand)
        hand.end()
        self._line.extendleft(sorted(hand.pages, reverse=True))
        if not self._hands:
            self._alone()


def _orders(waiting: "queue.SimpleQueue[str]") -> None:
    for line in sys.stdin:
        waiting.put(line)
    # The parser is gone, also when it was killed: nobody waits for a page.
    if sys.platform != "win32" and os.getpid() == os.getpgrp():
        _end_group(os.getpid())
    os._exit(0)


def main(source: Path, stop: float) -> None:
    """The helper: says when its engine works, then answers page by page."""
    if sys.platform != "win32":  # Ends a helper that hangs inside a native library.
        signal.signal(signal.SIGALRM, signal.SIG_DFL)
        signal.setitimer(signal.ITIMER_REAL, max(0.1, stop - time.time()) + 1)
    waiting: queue.SimpleQueue[str] = queue.SimpleQueue()
    threading.Thread(target=_orders, args=(waiting,), daemon=True).start()
    with opened(RawResource.load(source).body) as pdf:
        # A new process can wait long for its first recognition (engine/pdf/ocr.py). The
        # parser gives it no page before this one has come back.
        sample = sample_raster(pdf_ocr.SAMPLE, pdf_ocr.OCR_DPI)
        if isinstance(pdf, Rejected) or not pdf_ocr.recognise(sample, _READY_S):
            return
        print("ready", flush=True)
        while True:
            order, until = waiting.get().split()
            number, state, page = int(order), "left", None
            stop_at = time.monotonic() + float(until) - time.time()
            try:
                own = pdf.page(number)
                if own.blocks and not own.scanned:
                    state = "text"
                else:
                    # A refused page is not a blank one: the parser must read it. A blank one
                    # is not read again; it takes Tesseract as long as a page of text.
                    page = recognise_page(pdf, number, stop_at, strict=True)
            except Exception as exc:
                logger.debug("A page was left to the parser: %s", type(exc).__name__)
            print(json.dumps([number, state, page and packed(page)]), flush=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]), float(sys.argv[2]))
