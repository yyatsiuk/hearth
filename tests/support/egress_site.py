"""Small owned pages whose document and script use different loopback hostnames."""

import socket
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MAIN_MARKER = "EGRESS_MAIN_DOCUMENT_MARKER"
CHILD_MARKER = "EGRESS_CHILD_SCRIPT_MARKER"
TEXT_MARKER = "EGRESS_DIRECT_TEXT_MARKER"


@dataclass(frozen=True)
class SiteHit:
    path: str
    host: str
    headers: tuple[tuple[str, str], ...]
    proxy_authorization_present: bool


@dataclass(frozen=True)
class EgressSite:
    base: str
    port: int
    _hits: list[SiteHit] = field(default_factory=list, repr=False)

    @property
    def hits(self) -> tuple[SiteHit, ...]:
        return tuple(self._hits)


@contextmanager
def egress_site() -> Iterator[EgressSite]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            site._hits.append(
                SiteHit(
                    self.path,
                    self.headers.get("Host", ""),
                    tuple(
                        (name.lower(), value)
                        for name, value in self.headers.items()
                        if name.lower() in {"host", "user-agent", "accept", "x-synthetic-marker"}
                    ),
                    "Proxy-Authorization" in self.headers,
                )
            )
            status, kind, body, location = _response(site, self.path)
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if location:
                self.send_header("Location", location)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            pass

    class IPv6Server(ThreadingHTTPServer):
        address_family = socket.AF_INET6

        def server_bind(self) -> None:
            self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            super().server_bind()

    ipv4 = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    try:
        ipv6 = IPv6Server(("::1", ipv4.server_port), Handler)
    except BaseException:
        ipv4.server_close()
        raise
    site = EgressSite(f"http://127.0.0.1:{ipv4.server_port}", ipv4.server_port)
    servers = (ipv4, ipv6)
    threads = tuple(
        threading.Thread(target=server.serve_forever, daemon=True) for server in servers
    )
    for server, thread in zip(servers, threads, strict=True):
        server.daemon_threads = True
        thread.start()
    try:
        yield site
    finally:
        for server, thread in zip(servers, threads, strict=True):
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


def _response(site: EgressSite, path: str) -> tuple[int, str, bytes, str | None]:
    path = path.split("?", 1)[0]
    if path in {"/", "/article"}:
        body = (
            '<!doctype html><html lang="en"><head><title>Fixed route fixture</title>'
            '<link rel="icon" href="data:,"></head>'
            "<body><article><h1>Fixed route fixture</h1>"
            f"<p>{MAIN_MARKER}. This authored article checks the production browser route. "
            "Its text describes a local experiment with fixed network destinations, explicit "
            "policy decisions, and an authenticating proxy that receives the entire request. "
            "A separate script adds a second paragraph after loading from another hostname.</p>"
            '<p id="child-content"></p><p>The finished document must include both markers. '
            "The proxy must also observe the script connection, so text alone cannot prove "
            "that all network requests followed the selected route.</p>"
            '<a href="/notes.txt">Read the fixture notes</a></article>'
            f'<script src="http://localhost:{site.port}/child.js"></script></body></html>'
        )
        return 200, "text/html; charset=utf-8", body.encode(), None
    if path == "/child.js":
        body = (
            'document.getElementById("child-content").textContent = '
            f'"{CHILD_MARKER}. The child script reached this page through its own hostname. '
            'This paragraph confirms that normal script execution remains intact.";'
        )
        return 200, "application/javascript", body.encode(), None
    if path == "/notes.txt":
        return (
            200,
            "text/plain",
            (TEXT_MARKER + "\nSynthetic direct-tier content.\n").encode(),
            None,
        )
    if path == "/redirect":
        return 302, "text/plain", b"", f"http://localhost:{site.port}/notes.txt"
    if path == "/robots.txt":
        return (
            200,
            "text/plain",
            f"User-agent: *\nAllow: /\nSitemap: {site.base}/sitemap.xml\n".encode(),
            None,
        )
    if path == "/sitemap.xml":
        body = (
            '<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            f"<url><loc>{site.base}/article</loc></url><url><loc>{site.base}/notes.txt</loc></url>"
            "</urlset>"
        )
        return 200, "application/xml", body.encode(), None
    return 404, "text/plain", b"Synthetic fixture: not found", None
