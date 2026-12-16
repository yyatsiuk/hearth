"""Opening, owning and replacing files the same way on every system.

POSIX state is private by mode: folders 0700, files 0600. Windows has no such modes. There the
user's profile folder has an access list for this user, the system and the administrators, and
what is created below inherits it. Elsewhere a folder created with mode 0700 gets a list for its
owner, the system and the administrators (Python 3.12.4 and later).
"""

import errno
import os
import shutil
import stat
import sys
import time
from collections.abc import Callable
from pathlib import Path

# A virus scanner, the search indexer or another hearth process can hold a file for a moment.
# Windows then refuses to rename or delete it, where POSIX goes ahead.
_HELD_S, _RETRY_S = 2.0, 0.02
_JUNCTION = 0xA0000003  # IO_REPARSE_TAG_MOUNT_POINT
# Where a child process looks for its temporary folder.
TEMP_VARIABLES = ("TEMP", "TMP", "TMPDIR") if sys.platform == "win32" else ("TMPDIR",)
# Where the daemon keeps the person's temporary folder once those name its own.
USER_TEMP = "_HEARTH_USER_TEMP"


def is_link(path: str | Path, info: os.stat_result | None = None) -> bool:
    """A symbolic link, or a Windows junction, which needs no privilege to create."""
    found = Path(path).lstat() if info is None else info
    # Only Windows results carry a reparse tag.
    tag = getattr(found, "st_reparse_tag", 0)
    return stat.S_ISLNK(found.st_mode) or tag == _JUNCTION


def _refuse_link(path: str | Path) -> None:
    raise OSError(errno.ELOOP, os.strerror(errno.ELOOP), str(path))


def open_nofollow(path: str | Path, flags: int, mode: int = 0o600, *, wait: bool = True) -> int:
    """`os.open` that refuses a link in the last component: ELOOP on every system.

    With `wait=False` a pipe someone put at the path fails instead of blocking the open.
    """
    if sys.platform != "win32":
        return os.open(path, flags | os.O_NOFOLLOW | (0 if wait else os.O_NONBLOCK), mode)
    try:
        before = Path(path).lstat()
    except FileNotFoundError:
        before = None
    if before is not None and is_link(path, before):
        _refuse_link(path)
    descriptor = os.open(path, flags | os.O_BINARY, mode)
    if is_link(path):  # put there between the check and the open
        os.close(descriptor)
        _refuse_link(path)
    return descriptor


def short_path(path: str) -> str:
    """The 8.3 spelling Windows keeps of an existing path, such as `C:\\Users\\RUNNER~1`.

    The path itself where there is none: on other systems, and on drives without short names.
    """
    if sys.platform == "win32":
        import ctypes  # noqa: PLC0415 - Windows only

        buffer = ctypes.create_unicode_buffer(32768)  # the longest path Windows takes
        if ctypes.WinDLL("kernel32").GetShortPathNameW(path, buffer, len(buffer)):
            return buffer.value
    return path


def private_mode(path: Path) -> int:
    """The mode to create a folder with that only this user may open.

    Windows reads mode 0700 as "the owner", and what a program in an elevated terminal creates
    belongs to the Administrators group. The same person could then not open it from an ordinary
    terminal, so a folder in the profile inherits the profile's list, which names the person.
    """
    if sys.platform == "win32" and path.absolute().is_relative_to(Path.home()):
        return 0o777
    return 0o700


def make_private(descriptor: int) -> None:
    """Mode 0600. On Windows the folder's access list already covers the file."""
    if sys.platform != "win32":
        os.fchmod(descriptor, 0o600)


def set_mode(descriptor: int, mode: int) -> None:
    """Set POSIX permission bits; Windows keeps the access list the folder gave the file."""
    if sys.platform != "win32":
        os.fchmod(descriptor, mode)


def owned_by_user(info: os.stat_result) -> bool:
    """Whether this user owns the file. Windows reports no owner in `stat`, so always true."""
    if sys.platform == "win32":
        return True
    return info.st_uid == os.getuid()


def writable_by_others(info: os.stat_result) -> bool:
    """Group or world write permission. Windows mode bits are invented, so never true there."""
    return sys.platform != "win32" and bool(info.st_mode & 0o022)


def open_to_others(info: os.stat_result) -> bool:
    """Any group or world permission. Windows mode bits are invented, so never true there."""
    return sys.platform != "win32" and bool(info.st_mode & 0o077)


def disk_size(info: os.stat_result) -> int:
    """Bytes on disk, which can exceed the length; Windows reports the length alone."""
    if sys.platform == "win32":
        return info.st_size
    return max(info.st_size, info.st_blocks * 512)


def sync_directory(path: Path) -> None:
    """Make a rename in `path` durable. Windows offers no such call for a folder."""
    if sys.platform != "win32":
        descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def patiently[T](action: Callable[[], T], *, held_s: float = _HELD_S) -> T:
    """Open, rename or delete a file, waiting on Windows for whoever holds it."""
    deadline = time.monotonic() + held_s
    while True:
        try:
            return action()
        except PermissionError:
            if sys.platform != "win32" or time.monotonic() >= deadline:
                raise
            time.sleep(_RETRY_S)


def replace(source: str | Path, target: str | Path) -> None:
    """Atomically put `source` in place of `target`."""
    patiently(lambda: os.replace(source, target))  # noqa: PTH105 - accepts str and Path


def unlink(path: str | Path, *, missing_ok: bool = False) -> None:
    patiently(lambda: Path(path).unlink(missing_ok=missing_ok))


def remove_tree(path: str | Path, *, held_s: float = _HELD_S) -> None:
    patiently(lambda: shutil.rmtree(path), held_s=held_s)
