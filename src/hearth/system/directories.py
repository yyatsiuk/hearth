"""A folder held open while files inside it are created, replaced and removed.

POSIX works relative to a directory descriptor, so a folder swapped for a link after the check
cannot redirect a write. Windows has no calls relative to an open folder. There each step is a
path below a folder that was just checked not to be a link or a junction: the same refusals,
without protection from a program of the same user that swaps the folder in between.
"""

import errno
import os
import stat
import sys
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Protocol

from hearth.system.files import is_link, open_nofollow, replace, unlink


class Directory(Protocol):
    def open(self, name: str, flags: int, mode: int = 0o600, *, wait: bool = True) -> int:
        """Open a file in the folder; a link raises ELOOP."""

    def replace(self, source: str, target: str) -> None: ...

    def unlink(self, name: str) -> None: ...

    def names(self) -> list[str]: ...

    def files(self) -> list[str]:
        """The names of regular files; folders and links are left out."""

    def enter(self, name: str, *, create: bool = False, mode: int = 0o777) -> "Directory":
        """Open a folder in the folder, refusing a link. The caller closes it."""

    def close(self) -> None: ...


def _regular(directory: Path | int) -> list[str]:
    with os.scandir(directory) as entries:
        return [entry.name for entry in entries if entry.is_file(follow_symlinks=False)]


class PathDirectory:
    """The Windows form; plain Python, so its refusals are tested on every system."""

    def __init__(self, path: Path) -> None:
        info = path.lstat()
        if is_link(path, info):
            raise OSError(errno.ELOOP, os.strerror(errno.ELOOP), str(path))
        if not stat.S_ISDIR(info.st_mode):
            raise NotADirectoryError(errno.ENOTDIR, os.strerror(errno.ENOTDIR), str(path))
        self.path = path

    def open(self, name: str, flags: int, mode: int = 0o600, *, wait: bool = True) -> int:
        return open_nofollow(self.path / name, flags, mode, wait=wait)

    def replace(self, source: str, target: str) -> None:
        replace(self.path / source, self.path / target)

    def unlink(self, name: str) -> None:
        unlink(self.path / name)

    def names(self) -> list[str]:
        return [entry.name for entry in self.path.iterdir()]

    def files(self) -> list[str]:
        return _regular(self.path)

    def enter(self, name: str, *, create: bool = False, mode: int = 0o777) -> "PathDirectory":
        if create:
            with suppress(FileExistsError):
                (self.path / name).mkdir(mode=mode)
        return PathDirectory(self.path / name)

    def close(self) -> None:
        """Nothing is held open."""


if sys.platform != "win32":
    _FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW

    class DescriptorDirectory:
        def __init__(self, descriptor: int) -> None:
            self.descriptor = descriptor

        def open(self, name: str, flags: int, mode: int = 0o600, *, wait: bool = True) -> int:
            flags |= os.O_NOFOLLOW | (0 if wait else os.O_NONBLOCK)
            return os.open(name, flags, mode, dir_fd=self.descriptor)

        def replace(self, source: str, target: str) -> None:
            os.replace(source, target, src_dir_fd=self.descriptor, dst_dir_fd=self.descriptor)

        def unlink(self, name: str) -> None:
            os.unlink(name, dir_fd=self.descriptor)

        def names(self) -> list[str]:
            return os.listdir(self.descriptor)  # noqa: PTH208 - anchored directory descriptor

        def files(self) -> list[str]:
            return _regular(self.descriptor)

        def enter(
            self, name: str, *, create: bool = False, mode: int = 0o777
        ) -> "DescriptorDirectory":
            if create:
                with suppress(FileExistsError):
                    os.mkdir(name, mode, dir_fd=self.descriptor)
            return DescriptorDirectory(os.open(name, _FLAGS, dir_fd=self.descriptor))

        def close(self) -> None:
            os.close(self.descriptor)

    def _opened(path: Path) -> Directory:
        return DescriptorDirectory(os.open(path, _FLAGS))

else:

    def _opened(path: Path) -> Directory:
        return PathDirectory(path)


@contextmanager
def open_directory(
    path: Path, *below: str, create: bool = False, mode: int = 0o777
) -> Iterator[Directory]:
    """Hold `path`, or the folder `below` it, refusing a link at every step.

    With `create`, the folders below `path` are made when missing; `path` itself must exist.
    """
    directory = _opened(path)
    try:
        for name in below:
            child = directory.enter(name, create=create, mode=mode)
            directory.close()
            directory = child
        yield directory
    finally:
        directory.close()
