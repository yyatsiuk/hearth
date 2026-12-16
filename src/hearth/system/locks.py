"""Locks on open files between processes: `flock`, and `LockFileEx` on Windows.

Both belong to the open file. A second open of the same file conflicts, also inside one
process, and the lock ends when the file is closed or the process exits, however it exits.

One difference matters to callers: a child process that inherits a POSIX descriptor shares
its lock. On Windows no lock passes to a child, so a process has to take its own.
"""

import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Protocol


class HasFileno(Protocol):
    def fileno(self) -> int: ...


type LockTarget = int | HasFileno


def _descriptor(file: LockTarget) -> int:
    return file if isinstance(file, int) else file.fileno()


if sys.platform == "win32":
    import ctypes
    import msvcrt
    from ctypes import wintypes

    _EXCLUSIVE, _NONBLOCKING = 0x2, 0x1
    _ERROR_LOCK_VIOLATION, _ERROR_NOT_LOCKED = 33, 158
    # Windows locks are mandatory: a locked byte cannot be read through another handle. The
    # lock therefore covers one byte far past the end of any file hearth writes, which
    # LockFileEx allows.
    _OFFSET_HIGH = 0x7FFFFFFF

    class _Overlapped(ctypes.Structure):
        _fields_ = (
            ("Internal", ctypes.c_void_p),
            ("InternalHigh", ctypes.c_void_p),
            ("Offset", wintypes.DWORD),
            ("OffsetHigh", wintypes.DWORD),
            ("hEvent", wintypes.HANDLE),
        )

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.LockFileEx.argtypes = (
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(_Overlapped),
    )
    _kernel32.LockFileEx.restype = wintypes.BOOL
    _kernel32.UnlockFileEx.argtypes = (
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(_Overlapped),
    )
    _kernel32.UnlockFileEx.restype = wintypes.BOOL

    def _region() -> _Overlapped:
        region = _Overlapped()
        region.OffsetHigh = _OFFSET_HIGH
        return region

    def _acquire(file: LockTarget, flags: int) -> bool:
        handle = msvcrt.get_osfhandle(_descriptor(file))
        if _kernel32.LockFileEx(handle, flags, 0, 1, 0, ctypes.byref(_region())):
            return True
        error = ctypes.get_last_error()
        if flags & _NONBLOCKING and error == _ERROR_LOCK_VIOLATION:
            return False
        raise ctypes.WinError(error)

    def lock(file: LockTarget, *, shared: bool = False) -> None:
        """Wait for the lock."""
        _acquire(file, 0 if shared else _EXCLUSIVE)

    def try_lock(file: LockTarget, *, shared: bool = False) -> bool:
        """Take the lock now, or return False because someone else holds it."""
        return _acquire(file, _NONBLOCKING | (0 if shared else _EXCLUSIVE))

    def unlock(file: LockTarget) -> None:
        handle = msvcrt.get_osfhandle(_descriptor(file))
        if not _kernel32.UnlockFileEx(handle, 0, 1, 0, ctypes.byref(_region())):
            error = ctypes.get_last_error()
            if error != _ERROR_NOT_LOCKED:  # flock also accepts a file that is not locked
                raise ctypes.WinError(error)

else:
    import fcntl

    def lock(file: LockTarget, *, shared: bool = False) -> None:
        """Wait for the lock."""
        fcntl.flock(file, fcntl.LOCK_SH if shared else fcntl.LOCK_EX)

    def try_lock(file: LockTarget, *, shared: bool = False) -> bool:
        """Take the lock now, or return False because someone else holds it."""
        try:
            fcntl.flock(file, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        return True

    def unlock(file: LockTarget) -> None:
        fcntl.flock(file, fcntl.LOCK_UN)


@contextmanager
def directory_lock(directory: Path) -> Iterator[None]:
    """Wait for one owner of `directory`; leaving the block releases it.

    POSIX locks the directory itself, as every released version does. Windows cannot open a
    directory as a file, so the lock is a small file inside it.
    """
    if sys.platform == "win32":
        descriptor = os.open(directory / ".lock", os.O_RDWR | os.O_CREAT | os.O_BINARY, 0o600)
    else:
        descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        lock(descriptor)
        yield
    finally:
        os.close(descriptor)
