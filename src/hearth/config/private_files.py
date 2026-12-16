"""Owner-only creation for the state hearth keeps under `$HEARTH_HOME`.

Folders are made 0700 and files 0600 by explicit mode, not by a process umask, so a path the
user names (`save_to`, a crawl output folder) keeps the modes the user's own umask gives it.
Existing directories keep their modes. The creation helpers leave existing files alone;
the file opener also secures existing logs and saved artifacts when they are reopened.
On Windows the folder's access list does this work (hearth.system.files).
"""

import os
import stat
from pathlib import Path

from hearth.system.files import make_private, open_nofollow, private_mode

__all__ = [
    "private_directory",
    "private_file_opener",
    "secure_artifact",
    "write_private_bytes",
    "write_private_text",
]


def private_directory(path: Path) -> Path:
    """Create `path` and every missing parent as 0700; existing folders are left as they are."""
    missing: list[Path] = []
    current = path
    while not current.exists():
        missing.append(current)
        if current.parent == current:
            break
        current = current.parent
    for folder in reversed(missing):
        try:
            folder.mkdir(mode=private_mode(folder))
        except FileExistsError:  # another thread or process made it first
            continue
        folder.chmod(0o700)  # a restrictive umask can only narrow the mode; this pins it
    return path


def private_file_opener(path: str, flags: int) -> int:
    """Open a regular artifact privately, tightening older copies before writing to them."""
    return secure_artifact(open_nofollow(path, flags))


def secure_artifact(descriptor: int) -> int:
    """Refuse anything but a regular file and make it private; closes what it refuses."""
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise OSError("Expected a regular file")
        make_private(descriptor)
    except OSError:
        os.close(descriptor)
        raise
    return descriptor


def write_private_bytes(path: Path, data: bytes) -> None:
    """Write a file that is 0600 when this call creates it; an existing file keeps its mode."""
    private_directory(path.parent)
    descriptor = open_nofollow(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(data)


def write_private_text(path: Path, text: str) -> None:
    write_private_bytes(path, text.encode("utf-8"))
