"""Stop a Grok run after 25 tool calls, the same cap as Claude's 25 turns."""

import os
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import NamedTuple

from evals.capability.invalid import InvalidRun
from evals.capability.isolation import OWNER, REPO, Session
from evals.capability.steps import REQUEST_CAP

TOOL_CAP = REQUEST_CAP
WALL_SECONDS = 300


class _Run(NamedTuple):
    text: str
    errors: str
    seconds: float
    capped: bool
    code: int
    tool_cap: bool


def _cwd(cwd: Path) -> None:
    if any(cwd.iterdir()) or cwd.is_relative_to(OWNER / "src") or cwd.is_relative_to(REPO):
        raise InvalidRun("cwd", "agent must start in a new empty folder outside the source tree")


def _drain(stream: object, sink: bytearray) -> None:
    while True:
        block = stream.readline()  # type: ignore[attr-defined]
        if not block:
            return
        sink.extend(block)


def _count(stream: object, sink: bytearray, cap: int, stop: threading.Event) -> None:
    seen = 0
    while True:
        block = stream.readline()  # type: ignore[attr-defined]
        if not block:
            return
        sink.extend(block)
        if b'"tool_call"' in block and b"completed" in block:
            seen += 1
            if seen >= cap:
                stop.set()
                return


def invoke_capped(argv: list[str], session: Session, prompt: bytes, cap: int = TOOL_CAP) -> _Run:
    """Run argv and kill the process group once `cap` completed tool calls are seen."""
    _cwd(session.cwd)
    start = time.monotonic()
    out, err = bytearray(), bytearray()
    stop = threading.Event()
    with subprocess.Popen(  # noqa: S603 -- the arm argv, built in this process
        argv,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=session.cwd,
        env=dict(session.env),
        start_new_session=True,
    ) as proc:
        assert proc.stdin and proc.stdout and proc.stderr
        proc.stdin.write(prompt)
        proc.stdin.close()
        counted = threading.Thread(target=_count, args=(proc.stdout, out, cap, stop), daemon=True)
        drained = threading.Thread(target=_drain, args=(proc.stderr, err), daemon=True)
        counted.start()
        drained.start()
        capped = tool_cap = False
        while proc.poll() is None:
            if time.monotonic() - start >= WALL_SECONDS or stop.wait(0.2):
                capped = True
                tool_cap = stop.is_set()
                os.killpg(proc.pid, signal.SIGKILL)
                break
        proc.wait(timeout=5)
        counted.join(timeout=2)
        drained.join(timeout=2)
        code = proc.returncode if proc.returncode is not None else -9
    text, errors = out.decode(errors="replace"), err.decode(errors="replace")
    return _Run(text, errors, time.monotonic() - start, capped, code, tool_cap)
