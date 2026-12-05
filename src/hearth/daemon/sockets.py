"""Unix listener ownership. Call bind/unlink only while holding the startup lock."""

import fcntl
import os
import socket
import sys
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from hearth.tools.service_errors import DaemonUnavailable

# A running stdio client can still hold the old config.py and its socket paths.
if TYPE_CHECKING or "hearth.daemon.paths" not in sys.modules:
    from hearth.config.daemon_paths import paths as paths  # noqa: PLC0414
else:
    paths = sys.modules["hearth.daemon.paths"].paths

type Identity = tuple[int, int]


def socket_identity(path: Path) -> Identity | None:
    try:
        stat = path.stat()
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
    layout = paths()
    # Bind the same address an already-running stdio or native client holds.
    # The shared name refers to it even if the two paths are on different filesystems.
    path = layout.install_socket
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    previous_umask = os.umask(0o177)
    try:
        listener.bind(str(path))
        identity = socket_identity(path)
        assert identity is not None
        try:
            path.chmod(0o600)
            listener.listen(128)
            # Existing stop waiters retain their file descriptor. A waiter arriving
            # before the child publishes must never read its predecessor's acknowledgement.
            layout.lock.with_suffix(".shutdown").unlink(missing_ok=True)
            layout.socket.symlink_to(path)
        except BaseException:
            unlink_owned(path, identity)
            raise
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


class HomeOccupied(DaemonUnavailable):
    """A daemon still owns the home after its socket stopped accepting connections."""


@contextmanager
def claim_home() -> Iterator[int]:
    """Pass the locked open file description to the child before releasing our copy."""
    path = paths().lock.with_suffix(".owner")
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise HomeOccupied("The previous daemon still owns this home") from None
        yield fd
    finally:
        # LOCK_UN would also unlock the child's inherited copy.
        os.close(fd)


def _legacy_slots() -> Iterator[tuple[Path, Path]]:
    """An old starter leaves an installation lock in the home, even for a deep socket."""
    layout = paths()
    for lock in layout.lock.parent.glob("hearthd-????????.lock"):
        install = lock.stem.removeprefix("hearthd-")
        if all(c in "0123456789abcdef" for c in install):
            old = layout.model_copy(update={"install_id": install})
            yield old.install_socket, lock


def owner_active() -> bool:
    try:
        fd = os.open(
            paths().lock.with_suffix(".owner"), os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
        )
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        finally:
            os.close(fd)
    except FileNotFoundError:
        return False
    except BlockingIOError:
        return True
    return False


def legacy_slots() -> tuple[tuple[Path, Path], ...]:
    # The install address of a modern daemon that lost the shared name is draining.
    if owner_active():
        return ()
    return _addresses(tuple(_legacy_slots()))


def _addresses(slots: tuple[tuple[Path, Path], ...]) -> tuple[tuple[Path, Path], ...]:
    if not slots:
        return ()
    from hearth.daemon.processes import marked_daemon_homes  # noqa: PLC0415 - migration only

    layout = paths()
    addresses = dict.fromkeys(slots)
    for home in marked_daemon_homes(layout.home):
        if home != layout.home:
            # Older deep sockets hashed the spelling of --home, including symlinks.
            for _, lock in slots:
                old = layout.model_copy(
                    update={"home": home, "install_id": lock.stem.removeprefix("hearthd-")}
                )
                addresses[old.install_socket, lock] = None
    return tuple(addresses)


def _listening(address: Path) -> bool:
    if not address.is_socket():
        return False
    with socket.socket(socket.AF_UNIX) as probe:
        probe.settimeout(0.1)
        try:
            probe.connect(str(address))
        except (ConnectionRefusedError, FileNotFoundError):
            return False
        except TimeoutError:
            pass  # A full backlog belongs to a live listener too.
        return True


def still_serving(path: Path, identity: Identity) -> bool:
    if socket_identity(path) != identity:
        return False
    # A previously unseen, unmodified checkout can bind its own address without
    # ever taking the home lock. Drain rather than leave the home split indefinitely.
    foreign = tuple(slot for slot in _legacy_slots() if slot[1] != paths().install_lock)
    return not any(
        socket_identity(address) not in (None, identity) and _listening(address)
        for address, _ in _addresses(foreign)
    )


@contextmanager
def legacy_start_locks() -> Iterator[tuple[int, ...]]:
    # An older launcher may already have bound its socket but not yet spawned
    # a process. Hold the same locks through the last check, bind and spawn.
    layout = paths()
    with ExitStack() as files:
        foreign = []
        slots = dict(_legacy_slots())
        slots[layout.install_socket] = layout.install_lock
        for address, lock in slots.items():
            fd = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            files.callback(os.close, fd)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise HomeOccupied("Another client is starting the daemon") from None
            if _listening(address):
                raise HomeOccupied("A daemon already accepts connections in this home")
            if lock != layout.install_lock:
                foreign.append(fd)
        # Older launchers at known foreign slots cannot start over the new owner.
        yield tuple(foreign)


def previous_process_alive() -> bool:
    # Old daemons held no lifetime lock. During migration even their listener can
    # already be closed while their browser and in-flight requests are draining.
    from hearth.daemon.processes import marked_daemon_homes, under_roots  # noqa: PLC0415

    home = paths().home.resolve()
    return bool(marked_daemon_homes(paths().home)) or any(
        p.kind == "hearth daemon" and p.directory == home and p.process.pid != os.getpid()
        for p in under_roots((paths().home,))
    )


def release_listener(identity: Identity) -> None:
    layout = paths()
    unlink_owned(layout.socket, identity)
    unlink_owned(layout.install_socket, identity)
