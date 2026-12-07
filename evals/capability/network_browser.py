"""A loopback-only proxy pins checked public addresses for the independent Chromium read."""

import contextlib
import ipaddress
import select
import socket
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, urlunsplit

from evals.capability.network import Reject, Rules


@contextlib.contextmanager
def browser_proxy(rules: Rules) -> Iterator[str]:
    """Chromium does its own TLS, HTTP, JS and redirects; no curl responses enter its context."""
    locks: dict[str, threading.BoundedSemaphore] = {}
    since: dict[str, float] = {}
    guard = threading.Lock()

    class Proxy(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def _forward(self, tunnel: bool) -> None:
            url = "https://" + self.path if tunnel else self.path
            try:
                host = rules.check(url)
                parts = urlsplit(url)
                port = parts.port or (443 if tunnel else 80)
                ips = sorted({str(a[4][0]) for a in socket.getaddrinfo(host, port)})
                if not ips or any(not ipaddress.ip_address(ip).is_global for ip in ips):
                    raise Reject("nonpublic address")
                with guard:
                    slot = locks.setdefault(
                        host, threading.BoundedSemaphore(rules.concurrency(host))
                    )
                if not slot.acquire(timeout=10):
                    raise OSError("host busy")
                try:
                    with guard:
                        interval = rules.interval(host)
                        when = max(time.monotonic(), since.get(host, 0) + interval)
                        since[host] = when
                    time.sleep(max(0.0, when - time.monotonic()))
                    with socket.create_connection((ips[0], port), timeout=15) as remote:
                        if tunnel:
                            self.send_response_only(200)
                            self.end_headers()
                        else:
                            target = urlunsplit(("", "", parts.path or "/", parts.query, ""))
                            head = [
                                f"{self.command} {target} HTTP/1.1",
                                f"Host: {parts.netloc}",
                                "Connection: close",
                            ]
                            head.extend(
                                f"{k}: {v}"
                                for k, v in self.headers.items()
                                if k.lower()
                                not in {
                                    "host",
                                    "connection",
                                    "proxy-connection",
                                    "proxy-authorization",
                                    "authorization",
                                }
                            )
                            remote.sendall(("\r\n".join(head) + "\r\n\r\n").encode("latin1"))
                        self._relay(remote)
                finally:
                    slot.release()
            except (OSError, Reject, ValueError):
                with contextlib.suppress(OSError):
                    self.send_error(403)

        def _relay(self, remote: socket.socket) -> None:
            sockets = [remote, self.connection]
            while ready := select.select(sockets, [], [], 20)[0]:
                for side in ready:
                    data = side.recv(65_536)
                    if not data:
                        return
                    (self.connection if side is remote else remote).sendall(data)

        def do_CONNECT(self) -> None:
            self._forward(True)

        def do_GET(self) -> None:
            self._forward(False)

        do_HEAD = do_GET

    with ThreadingHTTPServer(("127.0.0.1", 0), Proxy) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()
