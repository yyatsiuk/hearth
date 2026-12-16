"""A stop waiter can still observe the old daemon after another binds its socket."""

import os
import stat
import tempfile
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import BinaryIO, Protocol

from hearth.config.daemon_paths import paths, uses_loopback
from hearth.daemon.sockets import Identity
from hearth.system.files import open_nofollow, owned_by_user, patiently, replace

_DONE, _FAILED = b"+", b"!"


class Receipt(Protocol):
    def status(self) -> bytes:
        """`+` after a verified browser teardown, `!` after a failed one, empty until then."""


def _header(identity: Identity) -> bytes:
    return f"{identity[0]}:{identity[1]}\n".encode()


@contextmanager
def publish(path: Path, identity: Identity) -> Iterator[None]:
    if uses_loopback():
        with _publish_result(path, identity):
            yield
        return
    # Each daemon publishes a different inode at the same path. A waiter keeps its
    # descriptor across replacement. Like the lock, one small file remains per home.
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(_header(identity))
            stream.flush()
            temporary.replace(path)
            try:
                yield
            except BaseException:
                stream.write(_FAILED)
                raise
            else:
                stream.write(_DONE)
        finally:
            stream.flush()
            temporary.unlink(missing_ok=True)


@contextmanager
def _publish_result(path: Path, identity: Identity) -> Iterator[None]:
    """Windows cannot rename an open file, so the result is written whole at the end."""
    result = _FAILED
    try:
        yield
        result = _DONE
    finally:
        descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".shutdown-")
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(_header(identity) + result)
        replace(temporary, path)


class _Stream:
    def __init__(self, stream: BinaryIO) -> None:
        self._stream = stream

    def status(self) -> bytes:
        return self._stream.read(1)


class _Result:
    """Without an identity, whatever the daemon that still holds the home's lock reports."""

    def __init__(self, path: Path, identity: Identity | None) -> None:
        self._path, self._identity = path, identity

    def status(self) -> bytes:
        # Asked first: a daemon that writes its result and exits between the two questions
        # must not look like one that exited without a result.
        running = paths().owner_active()
        try:
            descriptor = patiently(lambda: open_nofollow(self._path, os.O_RDONLY, wait=False))
            with os.fdopen(descriptor, "rb") as stream:
                header, result = stream.readline(100), stream.read(1)
        except FileNotFoundError:
            header = result = b""
        if self._identity is None:
            return b"" if running else (result or _DONE)
        if header == _header(self._identity):
            return result
        return b"" if running else _FAILED


def follow(stack: ExitStack, path: Path, identity: Identity | None) -> Receipt | None:
    if uses_loopback():
        return _Result(path, identity)
    try:
        fd = open_nofollow(path, os.O_RDONLY, wait=False)
        stream = stack.enter_context(os.fdopen(fd, "rb"))
        info = os.fstat(fd)
        if not owned_by_user(info) or not stat.S_ISREG(info.st_mode):
            raise OSError("Invalid daemon shutdown receipt")
    except FileNotFoundError:
        return None  # A daemon from before the receipt still speaks the same protocol.
    header = stream.readline(100)
    return _Stream(stream) if identity is None or header == _header(identity) else None
