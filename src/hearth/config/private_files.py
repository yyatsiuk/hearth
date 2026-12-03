"""Owner-only creation for the state hearth keeps under `$HEARTH_HOME`.

Folders are made 0700 and files 0600 by explicit mode, not by a process umask, so a path the
user names (`save_to`, a crawl output folder) keeps the modes the user's own umask gives it.
A folder or file that already exists is never changed: a home made group-readable on purpose
stays that way, and only what hearth creates is private.
"""

import os
from pathlib import Path

__all__ = ["private_directory", "write_private_bytes", "write_private_text"]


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
            folder.mkdir(mode=0o700)
        except FileExistsError:  # another thread or process made it first
            continue
        folder.chmod(0o700)  # a restrictive umask can only narrow the mode; this pins it
    return path


def write_private_bytes(path: Path, data: bytes) -> None:
    """Write a file that is 0600 when this call creates it; an existing file keeps its mode."""
    private_directory(path.parent)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(data)


def write_private_text(path: Path, text: str) -> None:
    write_private_bytes(path, text.encode("utf-8"))
