"""Owned local pages for exercising the real CLI, MCP server and daemon offline."""

import socket
import time
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock, Thread
from typing import ClassVar

from tests.support.pdf_builder import PdfBuilder


class LocalProductServer(ThreadingHTTPServer):
    address_family = socket.AF_INET6


class LocalProductHandler(BaseHTTPRequestHandler):
    hits: ClassVar[list[str]] = []
    crawl_lock: ClassVar[Lock] = Lock()
    crawl_active: ClassVar[int] = 0
    crawl_peak: ClassVar[int] = 0

    def do_GET(self) -> None:
        self.hits.append(self.path)
        status = 200
        content_type = "text/html"
        if self.path.startswith("/crawl/"):
            self._crawl_page()
            return
        if self.path == "/robots.txt":
            body = b"User-agent: *\nAllow: /\n"
            content_type = "text/plain"
        elif self.path == "/paper.pdf":
            body = (
                PdfBuilder().page().text(72, 72, "Consensus notes from the local workshop.").build()
            )
            content_type = "application/pdf"
        elif self.path == "/notes.txt":
            body = b"Local plain text preserves\n  exact indentation.\n"
            content_type = "text/plain"
        elif self.path == "/guide":
            sections = b"".join(
                b"<h2>"
                + name
                + b"</h2><p>"
                + (b"Step-by-step " + name + b" notes. ") * 40
                + b"</p>"
                for name in (b"Install", b"Configure", b"Deploy")
            )
            body = b"<title>Guide</title><main><h1>Guide</h1>" + sections + b"</main>"
        elif self.path == "/blocked":
            status = 403
            body = b"<title>Just a moment...</title><p>Checking your browser</p>"
        else:
            body = (
                b"<title>Local workshop</title><main><h1>Local workshop</h1><p>"
                + b"A complete synthetic article for documentation examples. " * 12
                + b"</p></main>"
            )
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if status == 403:
            self.send_header("cf-mitigated", "challenge")
        self.end_headers()
        self.wfile.write(body)

    def _crawl_page(self) -> None:
        cls = type(self)
        with cls.crawl_lock:
            cls.crawl_active += 1
            cls.crawl_peak = max(cls.crawl_peak, cls.crawl_active)
        try:
            time.sleep(0.75)
            links = "".join(f'<a href="/crawl/{i}">Chapter {i}</a>' for i in range(1, 7))
            body = (
                '<link rel="icon" href="data:,"><main><h1>Parallel workshop</h1>'
                + "<p>"
                + "A complete synthetic crawl article with useful details. " * 12
                + f"</p>{links}</main>"
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        finally:
            with cls.crawl_lock:
                cls.crawl_active -= 1

    def log_message(self, format: str, *args: object) -> None:
        pass


@contextmanager
def local_product_server() -> Iterator[str]:
    server = LocalProductServer(("::1", 0), LocalProductHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://[::1]:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
