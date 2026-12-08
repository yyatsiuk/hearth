"""Whether this process still belongs to a live macOS login session.

A process keeps the audit session and Mach bootstrap namespace of the login it started in.
On 2026-12-08 a login session restarted (WindowServer and loginwindow at 8:09 AM PT) while
the daemon, started the day before, kept running. From then on every Chrome launch it made
failed: through LaunchServices with `kLSNoExecutableErr` (-10827), and Playwright's
Chromium with a Mach rendezvous check-in error. The same launch from a process of the new
session worked, so such a daemon has to be replaced by one started from the new session.

The system configuration store lists the live GUI login sessions with their audit session
ids (`State:/Users/ConsoleUser`, `kCGSSessionAuditIDKey`; loginwindow creates a new id for
every login). A process whose own id is not listed outlived its login. A process that
cannot reach the store at all has lost its bootstrap namespace: clearing a process's
bootstrap port reproduces the -10827 failure exactly.

Every process that runs this check, client or daemon, gets the answer a daemon it starts
would get, because a child inherits both the audit session and the bootstrap port. When the
check cannot tell, nobody acts: the daemon does not report an ended session, and a client
does not replace a daemon.
"""

import asyncio
import ctypes
import logging
import re
import sys
import time
from collections.abc import Awaitable, Callable
from typing import Final

logger = logging.getLogger(__name__)

# The daemon's health reply carries the answer in a header: clients reject unknown health
# fields (docs/DESIGN.md section 7, Daemon identity).
HEADER: Final = "X-Hearth-Login-Session"
ENDED: Final = "ended"

_SCUTIL = "/usr/sbin/scutil"
_QUERY = b"show State:/Users/ConsoleUser\n"
_LISTED = re.compile(rb"^\s*kCGSSessionAuditIDKey : (\d+)\s*$", re.MULTILINE)
# scutil prints a Mach IPC error when it cannot reach the configuration server at all, as
# from a process without a bootstrap port: "(ipc/send) invalid destination port".
_UNREACHABLE = re.compile(rb"\(ipc/")
# Health answers within the client's one-second limit even while this check waits.
_CHECK_TIMEOUT_S = 0.5


class _Termid(ctypes.Structure):
    _fields_ = (
        ("port", ctypes.c_int32),
        ("type", ctypes.c_uint32),
        ("address", ctypes.c_uint32 * 4),
    )


class _AuditInfo(ctypes.Structure):
    # struct auditinfo_addr from <bsm/audit.h>
    _fields_ = (
        ("auid", ctypes.c_uint32),
        ("mask", ctypes.c_uint32 * 2),
        ("termid", _Termid),
        ("asid", ctypes.c_int32),
        ("flags", ctypes.c_uint64),
    )


def audit_session() -> int | None:
    """This process's audit session id, or None where it cannot be read."""
    if sys.platform != "darwin":
        return None
    info = _AuditInfo()
    libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
    if libc.getaudit_addr(ctypes.byref(info), ctypes.sizeof(info)):
        logger.warning(
            {
                "operation": "diagnostic",
                "event": "audit_session_unreadable",
                "reason": ctypes.get_errno(),
            }
        )
        return None
    return int(info.asid)


def outlived(own: int | None, listing: bytes) -> bool | None:
    """Whether scutil's listing of the live GUI sessions shows that this process outlived its own.

    None when it cannot tell: nobody is logged in at the screen, or the own id is unreadable.
    """
    if _UNREACHABLE.search(listing):
        return True
    listed = {int(value) for value in _LISTED.findall(listing)}
    if not listed or own is None:
        return None
    return own not in listed


async def ended() -> bool | None:
    """Whether this process outlived the login session it started in; None if it cannot tell."""
    if sys.platform != "darwin":
        return False
    try:
        process = await asyncio.create_subprocess_exec(
            _SCUTIL,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
    except OSError as exc:
        logger.warning(
            {
                "operation": "diagnostic",
                "event": "login_session_unknown",
                "reason": type(exc).__name__,
            }
        )
        return None
    try:
        listing, _ = await asyncio.wait_for(process.communicate(_QUERY), _CHECK_TIMEOUT_S)
    except TimeoutError:
        logger.warning(
            {"operation": "diagnostic", "event": "login_session_unknown", "reason": "timeout"}
        )
        return None
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    return outlived(audit_session(), listing)


class SessionWatch:
    """The daemon's own answer for its health replies, asked again after a short interval."""

    def __init__(
        self, check: Callable[[], Awaitable[bool | None]] = ended, interval_s: float = 2.0
    ) -> None:
        self._check = check
        self._interval_s = interval_s
        self._answer = False
        self._asked_at: float | None = None
        self._lock = asyncio.Lock()

    def _fresh(self) -> bool:
        return self._asked_at is not None and time.monotonic() - self._asked_at < self._interval_s

    async def ended(self) -> bool:
        if self._fresh():
            return self._answer
        async with self._lock:
            if not self._fresh():
                answer = await self._check() is True
                if answer and not self._answer:
                    logger.warning({"operation": "diagnostic", "event": "login_session_ended"})
                self._answer, self._asked_at = answer, time.monotonic()
        return self._answer
