"""Stand in for a running daemon: what its clients look at besides the answers it gives."""

import socket
from collections.abc import Iterator
from contextlib import contextmanager

from hearth.config.daemon_paths import paths
from hearth.daemon import shutdown_receipt, sockets


@contextmanager
def running_daemon() -> Iterator[None]:
    """Own the home behind an existing address; leaving the block is a clean exit."""
    layout = paths()
    layout.lock.parent.mkdir(parents=True, exist_ok=True)
    identity = sockets.socket_identity(layout.socket)
    assert identity is not None
    receipt = layout.lock.with_suffix(".shutdown")
    with sockets.claim_home(), shutdown_receipt.publish(receipt, identity):
        yield


@contextmanager
def loopback_address() -> Iterator[socket.socket]:
    """Own the home and publish a port. Clients send nothing to a port without an owner."""
    paths().lock.parent.mkdir(parents=True, exist_ok=True)
    with sockets.claim_home(), sockets.bind_loopback("test").listener as listener:
        yield listener
