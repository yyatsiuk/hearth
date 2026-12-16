"""Run a daemon that loses its macOS login session while it runs, as on 2026-12-08.

That day the login session restarted while the daemon kept running. From then on its
`open -a "Google Chrome"` failed with `kLSNoExecutableErr` (-10827), while the same command
from a new shell worked. A process whose Mach bootstrap port is cleared fails in exactly
that way, so the daemon started here clears its own on SIGUSR1: its later children (`open`,
`scutil`, `pgrep`) and its own lookups then have no login session to reach.

This module deliberately does not import hearth's own session check: it is the oracle that
check is tested against.

    python -P tests/support/ended_session.py --home <dir>   # serve, then: kill -USR1 <pid>
"""

import ctypes
import re
import runpy
import signal
import subprocess
import sys
from pathlib import Path
from types import FrameType

_LIBSYSTEM = "/usr/lib/libSystem.B.dylib"
_TASK_BOOTSTRAP_PORT = 4


def lose_session(signum: int = 0, frame: FrameType | None = None) -> None:
    libc = ctypes.CDLL(_LIBSYSTEM)
    task = ctypes.c_uint32.in_dll(libc, "mach_task_self_").value
    # Children inherit the task's special port; this process's own lookups use the global.
    if libc.task_set_special_port(task, _TASK_BOOTSTRAP_PORT, 0):
        raise OSError("could not clear the bootstrap port")
    ctypes.c_uint32.in_dll(libc, "bootstrap_port").value = 0


def daemon_command(home: str) -> list[str]:
    # Run as a script: the daemon's sys.path has no repository root to import tests from.
    return [sys.executable, "-P", str(Path(__file__).resolve()), "--home", home]


class _Termid(ctypes.Structure):
    _fields_ = (
        ("port", ctypes.c_int32),
        ("type", ctypes.c_uint32),
        ("address", ctypes.c_uint32 * 4),
    )


class _AuditInfo(ctypes.Structure):
    _fields_ = (
        ("auid", ctypes.c_uint32),
        ("mask", ctypes.c_uint32 * 2),
        ("termid", _Termid),
        ("asid", ctypes.c_int32),
        ("flags", ctypes.c_uint64),
    )


def in_live_gui_session() -> bool:
    """Whether this process belongs to a GUI login session macOS lists as live."""
    if sys.platform != "darwin":
        return False
    info = _AuditInfo()
    if ctypes.CDLL(_LIBSYSTEM).getaudit_addr(ctypes.byref(info), ctypes.sizeof(info)):
        return False
    listed = subprocess.run(
        ["/usr/sbin/scutil"],
        input="show State:/Users/ConsoleUser\n",
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
        encoding="utf-8",
    ).stdout
    return str(info.asid) in re.findall(r"kCGSSessionAuditIDKey : (\d+)", listed)


if __name__ == "__main__":
    signal.signal(signal.SIGUSR1, lose_session)
    sys.argv = ["hearth.daemon", *sys.argv[1:]]
    runpy.run_module("hearth.daemon", run_name="__main__", alter_sys=True)
