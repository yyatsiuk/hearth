"""Read-only HTTP forward proxy for the isolated benchmark shell (container entry point)."""

import ipaddress
import select
import socket
import sys
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import SplitResult, urlsplit

DOCKER_NAMES = ("host.docker.internal", "gateway.docker.internal", "kubernetes.docker.internal")


def public_address(host: str, port: int, excluded: set[str]) -> str:
    if host.lower().rstrip(".").endswith(".docker.internal"):
        raise ValueError("Docker service")
    # Pin the dial to the inspected IPv4 result. A second DNS lookup could rebind it.
    addresses = socket.gethostbyname_ex(host)[2]
    for value in addresses:
        addr = ipaddress.IPv4Address(value)
        if not addr.is_global or addr.is_multicast or addr.is_reserved or value in excluded:
            raise ValueError("non-public address")
    if not addresses or port not in (80, 443):
        raise ValueError("only public web ports are allowed")
    return addresses[0]


def endpoint(request: str, connect: bool) -> tuple[str, int, SplitResult]:
    parsed = urlsplit("//" + request if connect else request)
    if parsed.username is not None or not parsed.hostname or parsed.fragment:
        raise ValueError("invalid authority")
    if connect:
        if parsed.port != 443 or parsed.path or parsed.query:
            raise ValueError("CONNECT requires an HTTPS authority")
    elif parsed.scheme != "http" or (parsed.port or 80) != 80:
        raise ValueError("expected an HTTP URL")
    return parsed.hostname, parsed.port or 80, parsed


class Proxy(BaseHTTPRequestHandler):
    excluded: set[str]
    timeout = 25
    # Leave CONNECT bytes on the socket, including any TLS handshake sent after its headers.
    rbufsize = 0

    def log_message(self, format: str, *args: object) -> None:
        pass  # Never retain sampled URLs or request headers.

    def forward(self, *, connect: bool) -> None:
        try:
            host, port, target = endpoint(self.path, connect)
            address = public_address(host, port, self.excluded)
        except (OSError, ValueError):
            self.send_error(403)
            return
        try:
            upstream = socket.create_connection((address, port), timeout=20)
        except OSError:
            self.send_error(502)
            return
        with upstream:
            if connect:
                self.send_response_only(200, "Connection established")
                self.end_headers()
                tunnel(self.connection, upstream)
                return
            # Rebuild a single origin-form request. No client hop-by-hop headers or bodies.
            path = target.path or "/"
            if target.query:
                path += "?" + target.query
            request = [f"{self.command} {path} HTTP/1.0", f"Host: {host}", "Connection: close"]
            for name in ("Accept", "Accept-Encoding", "Accept-Language", "User-Agent", "Range"):
                value = self.headers.get(name, "")
                if value and "\r" not in value and "\n" not in value:
                    request.append(f"{name}: {value}")
            upstream.sendall(("\r\n".join(request) + "\r\n\r\n").encode("latin-1"))
            while block := upstream.recv(65536):
                self.connection.sendall(block)

    def do_CONNECT(self) -> None:
        self.forward(connect=True)

    def do_GET(self) -> None:
        self.forward(connect=False)

    do_HEAD = do_GET


def tunnel(client: socket.socket, upstream: socket.socket) -> None:
    peers = {client: upstream, upstream: client}
    while ready := select.select(list(peers), [], [], 100)[0]:
        for stream in ready:
            data = stream.recv(65536)
            if not data:
                return
            peers[stream].sendall(data)


if __name__ == "__main__":
    # A locally assigned host address can be globally routable on some networks.
    Proxy.excluded = set(sys.argv[1:])
    for service in DOCKER_NAMES:
        # Docker Engine on Linux need not define Docker Desktop aliases.
        with suppress(socket.gaierror):
            Proxy.excluded.update(socket.gethostbyname_ex(service)[2])
    ThreadingHTTPServer((socket.gethostbyname("capbench-egress"), 3128), Proxy).serve_forever()
