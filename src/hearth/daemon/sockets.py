"""Unix listener ownership. Call bind/unlink only while holding the startup lock."""

import os
import socket
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

# A running stdio client can still hold the old config.py and its socket paths.
if TYPE_CHECKING or "hearth.daemon.paths" not in sys.modules:
    from hearth.config.daemon_paths import paths as paths  # noqa: PLC0414
else:
    paths = sys.modules["hearth.daemon.paths"].paths

type Identity = tuple[int, int]


def socket_identity(path: Path) -> Identity | None:
    try:
        stat = path.lstat()
    except FileNotFoundError:
        return None
    return stat.st_dev, stat.st_ino


def unlink_owned(path: Path, identity: Identity) -> None:
    if socket_identity(path) == identity:
        path.unlink(missing_ok=True)


@dataclass(frozen=True)
class Binding:
    listener: socket.socket
    identity: Identity


def bind_listener() -> Binding:
    path = paths().socket
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    previous_umask = os.umask(0o177)
    try:
        listener.bind(str(path))
        identity = socket_identity(path)
        assert identity is not None
        path.chmod(0o600)
        listener.listen(128)
        return Binding(listener, identity)
    except BaseException:
        listener.close()
        raise
    finally:
        os.umask(previous_umask)


def inherited_listener() -> Binding | None:
    descriptor = os.environ.pop("HEARTH_LISTENER_FD", None)
    if descriptor is None:
        return None
    device, inode = os.environ.pop("HEARTH_LISTENER_ID").split(":")
    return Binding(socket.socket(fileno=int(descriptor)), (int(device), int(inode)))
