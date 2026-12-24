"""The text outside the main text comes from the page Chrome already loaded."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from hearth.engine import Engine
from hearth.engine.document.outside_text import META
from hearth.reading.focus import focused

pytestmark = pytest.mark.browser

PAGE = (
    "<!doctype html><title>Harbour guide</title><main><h1>Harbour guide</h1>"
    + "<p>The pilot meets every vessel at the outer buoy and brings it to its berth.</p>" * 6
    + "</main><footer><p>The harbour office opens at 7:45 on weekdays.</p></footer>"
)


async def test_the_footer_is_kept_beside_the_main_text_without_a_second_load() -> None:
    hits: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            # hearth's own plain request is the background HTTP-first comparison.
            if not self.headers.get("User-Agent", "").startswith("hearth/"):
                hits.append(self.path)
            self.send_response(200 if self.path == "/guide" else 404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            if self.path == "/guide":
                self.wfile.write(PAGE.encode())

        def log_message(self, format: str, *args: object) -> None:
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            async with Engine() as engine:
                with focused("when does the harbour office open", 30_000):
                    document = await engine.scrape(f"http://127.0.0.1:{server.server_port}/guide")
        finally:
            server.shutdown()
            thread.join()
    assert document.ok, document.error
    assert "7:45" not in document.markdown
    assert "opens at 7:45 on weekdays" in document.meta[META]
    assert hits.count("/guide") == 1
