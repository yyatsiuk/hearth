"""Loopback listeners for the browser probe. Count TCP accepts before HTTP or TLS."""

import base64
import hashlib
import socket
import ssl
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.parse import urlsplit


class Site(ThreadingHTTPServer):
    def __init__(self, tls: ssl.SSLContext | None) -> None:
        super().__init__(("127.0.0.1", 0), Handler)
        self.tls = tls
        self.accepts = 0
        self.hits: list[tuple[str, float]] = []
        self.requests: list[tuple[str, dict[str, str]]] = []
        self.html: dict[str, str] = {}
        self.redirects: dict[str, str] = {}
        self.javascript: dict[str, str] = {}
        self.rate_limited: set[str] = set()
        self.statuses: dict[str, int] = {}
        self.headers: dict[str, dict[str, str]] = {}

    def get_request(self) -> tuple[socket.socket, tuple[str, int]]:
        connection, address = super().get_request()
        self.accepts += 1
        if self.tls:
            connection = self.tls.wrap_socket(connection, server_side=True)
        return connection, address

    def url(self, path: str, *, host: str = "fixture.test") -> str:
        scheme = "https" if self.tls else "http"
        return f"{scheme}://{host}:{self.server_port}{path}"

    def timestamps(self, path: str) -> list[float]:
        return [stamp for observed, stamp in self.hits if observed == path]


class Handler(BaseHTTPRequestHandler):
    server: Site

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        self.server.hits.append((path, time.monotonic()))
        self.server.requests.append((path, dict(self.headers.items())))
        if path in self.server.rate_limited:
            self.send_response(429)
            self.send_header("Retry-After", "120")
            self.end_headers()
        elif path in self.server.redirects:
            self.send_response(302)
            self.send_header("Location", self.server.redirects[path])
            self.end_headers()
        elif path == "/socket" and self.headers.get("Upgrade", "").lower() == "websocket":
            self.protocol_version = "HTTP/1.1"
            self.send_response(101)
            key = self.headers["Sec-WebSocket-Key"] + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
            self.send_header(
                "Sec-WebSocket-Accept",
                base64.b64encode(
                    hashlib.sha1(key.encode(), usedforsecurity=False).digest()
                ).decode(),
            )
            self.send_header("Connection", "Upgrade")
            self.send_header("Upgrade", "websocket")
            self.end_headers()
        else:
            script = self.server.javascript.get(path)
            body = script if script is not None else self.server.html.get(path, "")
            self.send_response(self.server.statuses.get(path, 200 if body else 404))
            self.send_header("Content-Type", "application/javascript" if script else "text/html")
            self.send_header("Content-Length", str(len(body.encode())))
            for name, value in self.server.headers.get(path, {}).items():
                self.send_header(name, value)
            self.end_headers()
            with suppress(BrokenPipeError, ConnectionResetError):
                self.wfile.write(body.encode())

    def log_message(self, format: str, *args: object) -> None:
        pass


@contextmanager
def serve(tls: ssl.SSLContext | None = None) -> Iterator[Site]:
    with Site(tls) as site:
        thread = Thread(target=site.serve_forever, daemon=True)
        thread.start()
        try:
            yield site
        finally:
            site.shutdown()
            thread.join()
