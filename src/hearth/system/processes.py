"""Whose a process is, whether it still runs, and what it is called."""

import getpass
import logging
import os
import re
import subprocess
import sys
import time
from collections.abc import Collection
from pathlib import Path

import psutil

logger = logging.getLogger(__name__)


def is_running(pid: int) -> bool:
    # Never os.kill(pid, 0): on Windows signal 0 is CTRL_C_EVENT and reaches the console.
    return psutil.pid_exists(pid)


def user_name() -> str:
    """This user's login name."""
    if sys.platform == "win32":
        return getpass.getuser()
    import pwd  # noqa: PLC0415 - POSIX only

    return pwd.getpwuid(os.getuid()).pw_name


def is_mine(process: psutil.Process) -> bool:
    """Whether this user runs `process`. Raises psutil.NoSuchProcess when it is gone."""
    if sys.platform == "win32":
        try:
            # DOMAIN\\user; Windows refuses the question for other users' processes.
            return process.username() == psutil.Process().username()
        except psutil.AccessDenied:
            return False
    return process.uids().real == os.getuid()


def orphaned(process: psutil.Process) -> bool:
    """Whether the process that started this one is gone. Raises psutil.NoSuchProcess."""
    if sys.platform == "win32":
        return process.parent() is None  # Windows keeps the dead parent's PID.
    parent = process.ppid()
    if parent == 1 or sys.platform != "linux":
        return parent == 1
    # In a desktop session the person's own systemd adopts what lost its parent.
    return psutil.Process(parent).name() == "systemd"


def descendants(pid: int) -> tuple[psutil.Process, ...]:
    """Every live process below `pid`; empty when it already exited."""
    try:
        return tuple(psutil.Process(pid).children(recursive=True))
    except psutil.Error:
        return ()


def arguments(process: psutil.Process) -> list[str]:
    """The command line of `process`.

    Raises psutil.NoSuchProcess when it has exited, and psutil.AccessDenied when it runs and
    the system refuses.
    """
    try:
        return process.cmdline()
    except (psutil.AccessDenied, SystemError) as exc:
        # A process that is exiting can hide its arguments before its PID disappears. psutil
        # 7.2 reports that on macOS as "access denied" and at times, by a fault of its own,
        # as SystemError.
        for attempt in range(3):
            if not process.is_running() or process.status() == psutil.STATUS_ZOMBIE:
                raise psutil.NoSuchProcess(process.pid) from exc
            if attempt < 2:
                time.sleep(0.05)
        raise psutil.AccessDenied(process.pid) from exc


def plain_name(executable: str | Path) -> str:
    """A program's lower-case name without the Windows suffix: `chrome` for `chrome.exe`."""
    return Path(executable).name.lower().removesuffix(".exe")


def _pgrep(pattern: str) -> list[int] | None:
    """PIDs of this user's processes whose arguments match, or None if pgrep cannot list."""
    if sys.platform != "darwin":
        raise NotImplementedError("only macOS needs pgrep")
    reason: int | str
    try:
        result = subprocess.run(  # noqa: S603
            ["/usr/bin/pgrep", "-U", str(os.getuid()), "-f", "--", pattern],
            capture_output=True,
            timeout=5,
            check=False,
        )
    except subprocess.TimeoutExpired:
        reason = "timeout"
    except OSError as exc:
        reason = type(exc).__name__
    else:
        if result.returncode in (0, 1):
            return [int(pid) for pid in result.stdout.split()]
        reason = result.returncode
    # pgrep asks sysmond for the process list. A daemon that outlived its login session
    # cannot reach it ("sysmond service not found", status 3), yet must still find its
    # browsers to stop cleanly for its replacement (hearth.daemon.login_session).
    logger.warning({"operation": "diagnostic", "event": "pgrep_failed", "reason": reason})
    return None


def _scan(pattern: str, names: Collection[str] | None) -> list[psutil.Process]:
    """The same selection as pgrep -U -f, read from the system through psutil.

    Windows lists no arguments cheaply, so with `names` it reads them only for programs of
    that name, and it skips a process that refuses the question (another session's, or an
    elevated one).
    """
    expression = re.compile(pattern, re.IGNORECASE if sys.platform == "win32" else 0)
    found = []
    for process in psutil.process_iter():
        try:
            if names is not None and plain_name(process.name()) not in names:
                continue
            if is_mine(process) and expression.search(" ".join(process.cmdline())):
                found.append(process)
        except (psutil.NoSuchProcess, psutil.AccessDenied, SystemError):
            continue  # SystemError: see `arguments`.
    return found


def matching(pattern: str, names: Collection[str]) -> list[psutil.Process]:
    """This user's processes whose arguments match the regular expression `pattern`.

    `names` are program names in the form `plain_name` gives. Windows reads the arguments of
    those programs alone; macOS and Linux match on arguments and leave the program for the
    caller to check. Linux publishes them in /proc, so it needs no pgrep, which small
    installations lack.
    """
    if sys.platform != "darwin":
        return _scan(pattern, names if sys.platform == "win32" else None)
    pids = _pgrep(pattern)
    if pids is None:
        return _scan(pattern, None)
    found = []
    for pid in pids:
        try:
            process = psutil.Process(pid)
            if is_mine(process):
                found.append(process)
        except psutil.NoSuchProcess:
            continue
    return found
