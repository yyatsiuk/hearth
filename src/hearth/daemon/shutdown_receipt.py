"""A stop waiter can still observe the old daemon after another binds its socket."""

import os
import stat
import tempfile
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import BinaryIO

from hearth.daemon.sockets import Identity


def _header(identity: Identity) -> bytes:
    return f"{identity[0]}:{identity[1]}\n".encode()


@contextmanager
def publish(path: Path, identity: Identity) -> Iterator[None]:
    # Each daemon publishes a different inode at the same path. A waiter keeps its
    # descriptor across replacement. Like the lock, one small file remains per install.
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(_header(identity))
            stream.flush()
            temporary.replace(path)
            try:
                yield
            except BaseException:
                stream.write(b"!")
                raise
            else:
                stream.write(b"+")
        finally:
            stream.flush()
            temporary.unlink(missing_ok=True)


def follow(stack: ExitStack, path: Path, identity: Identity | None) -> BinaryIO | None:
    if identity is None:
        return None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        stream = stack.enter_context(os.fdopen(fd, "rb"))
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or not stat.S_ISREG(info.st_mode):
            raise OSError("Invalid daemon shutdown receipt")
    except FileNotFoundError:
        return None  # A daemon from before the receipt still speaks the same protocol.
    return stream if stream.readline(100) == _header(identity) else None
