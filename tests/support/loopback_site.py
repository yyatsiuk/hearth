"""A fixture site that answers on `localhost` as fast on Windows as elsewhere."""

import socket
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

from tests.support.platform import WINDOWS


class _LoopbackV6(ThreadingHTTPServer):
    address_family = socket.AF_INET6


@contextmanager
def serve_loopback(handler: type[BaseHTTPRequestHandler]) -> Iterator[int]:
    """Serve `handler` and yield its port."""
    servers = [ThreadingHTTPServer(("127.0.0.1", 0), handler)]
    port = servers[0].server_port
    if WINDOWS:
        # `localhost` is ::1 first. Windows takes two seconds to report a refused connection,
        # so every request to it would wait for the other address.
        servers.append(_LoopbackV6(("::1", port), handler))
    # The default poll can add half a second to every shutdown, even on an idle site.
    threads = [Thread(target=server.serve_forever, args=(0.01,), daemon=True) for server in servers]
    for thread in threads:
        thread.start()
    try:
        yield port
    finally:
        for server in servers:
            server.shutdown()
            server.server_close()
        for thread in threads:
            thread.join()
