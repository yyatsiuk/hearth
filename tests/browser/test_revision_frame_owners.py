import contextlib
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler
from threading import Event
from urllib.parse import urlsplit

import pytest
from playwright.async_api import CDPSession, Frame, Page
from tests.support.loopback_site import serve_loopback

from hearth.engine import Engine
from hearth.engine.snapshot import page as snapshot
from hearth.engine.snapshot.page import Node

pytestmark = pytest.mark.browser


@pytest.fixture
def frame_race_server() -> Iterator[tuple[str, Event]]:
    release = Event()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            port = self.server.server_port
            path = urlsplit(self.path).path
            if path == "/release-late":
                release.wait(10)
                body = "ready"
            elif path == "/hidden-frames":
                hidden = "".join(
                    f'<iframe style="display:none" src="http://localhost:{port}/hidden-child"></iframe>'
                    for _ in range(12)
                )
                protected = "".join(
                    f'<{tag} {attributes}><iframe style="display:none" '
                    f'src="http://localhost:{port}/protected-child?{panel}"></iframe></{tag}>'
                    for panel, tag, attributes in (
                        ("folded", "details", ""),
                        ("tabbed", "section", 'role="tabpanel" style="display:none"'),
                        ("accordion", "section", 'class="accordion" style="display:none"'),
                    )
                )
                body = (
                    "<main><h1>Hidden frame article</h1><p>The main article is complete.</p>"
                    f'<iframe src="http://localhost:{port}/visible-child"></iframe>'
                    + hidden
                    + protected
                    + "</main>"
                )
            elif path == "/hidden-child":
                body = (
                    "<p>Hidden iframe text must not be read.</p>"
                    '<iframe srcdoc="<p>Hidden nested frame.</p>"></iframe>'
                )
            elif path == "/protected-child":
                panel = urlsplit(self.path).query
                body = (
                    f"<p>Protected {panel} frame text remains readable.</p>"
                    f'<iframe style="display:none" '
                    f'src="http://127.0.0.1:{port}/protected-nested?{panel}"></iframe>'
                )
            elif path == "/protected-nested":
                panel = urlsplit(self.path).query
                body = f"<p>Nested {panel} target text also remains readable.</p>"
            elif path == "/visible-child":
                body = (
                    "<p>The readable cross-origin child stays in the captured article.</p>"
                    '<iframe srcdoc="<p>Its nested inline text also survives.</p>"></iframe>'
                )
            elif path == "/late-child":
                body = "<p>This child has no owner in the already captured parent.</p>"
            else:
                body = f"""<main><h1>Frame owner race</h1>
                <p>The parent article was ready before the extra frames appeared.</p>
                <p>{"Each station keeps its own log of the day. " * 6}</p>
                <iframe src="http://localhost:{port}/visible-child"></iframe></main>
                <script>fetch('/release-late').then(async () => {{
                  for (let i = 0; i < 18; i++) {{
                    await new Promise(resolve => {{
                      const frame = document.createElement('iframe');
                      frame.src = 'http://localhost:{port}/late-child';
                      frame.onload = resolve; document.body.append(frame);
                    }});
                  }}
                  document.body.dataset.lateReady = 'yes';
                }});</script>"""
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            with contextlib.suppress(BrokenPipeError):
                self.wfile.write(body.encode())

        def log_message(self, format: str, *args: object) -> None:
            pass

    with serve_loopback(Handler) as port:
        try:
            yield f"http://127.0.0.1:{port}/", release
        finally:
            release.set()


async def test_frames_created_after_parent_capture_are_not_snapshotted(
    frame_race_server: tuple[str, Event], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, release = frame_race_server
    original = snapshot.attach_frames
    late_reads: list[Frame] = []

    async def observed_attach(
        page: Page, session: CDPSession, parent: Node, read, *rest: object
    ) -> Node:
        release.set()
        await page.wait_for_function("document.body.dataset.lateReady === 'yes'", timeout=5000)

        async def observed_read(child_session: CDPSession, frame: Frame) -> Node:
            if urlsplit(frame.url).path == "/late-child":
                late_reads.append(frame)
            return await read(child_session, frame)

        return await original(page, session, parent, observed_read, *rest)

    monkeypatch.setattr(snapshot, "attach_frames", observed_attach)
    async with Engine() as engine:
        doc = await engine.scrape(root)
    assert doc.ok, doc.error
    assert "The parent article was ready" in doc.markdown
    assert "readable cross-origin child stays" in doc.markdown
    assert "nested inline text also survives" in doc.markdown
    assert "This child has no owner" not in doc.markdown
    assert late_reads == [], "A frame created after the parent snapshot cannot be attached"


async def test_hidden_frame_branches_are_skipped_but_revealable_panels_survive(
    frame_race_server: tuple[str, Event], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _ = frame_race_server
    original = snapshot.attach_frames
    hidden_reads: list[Frame] = []

    async def observed_attach(
        page: Page, session: CDPSession, parent: Node, read, *rest: object
    ) -> Node:
        async def observed_read(child_session: CDPSession, frame: Frame) -> Node:
            if urlsplit(frame.url).path == "/hidden-child":
                hidden_reads.append(frame)
            return await read(child_session, frame)

        return await original(page, session, parent, observed_read, *rest)

    monkeypatch.setattr(snapshot, "attach_frames", observed_attach)
    async with Engine() as engine:
        doc = await engine.scrape(root + "hidden-frames")
    assert doc.ok, doc.error
    assert "The main article is complete." in doc.markdown
    assert "readable cross-origin child stays" in doc.markdown
    # Each panel has a sentence of its own: equal ones are read once (repeated_blocks.py).
    for panel in ("folded", "tabbed", "accordion"):
        assert doc.markdown.count(f"Protected {panel} frame text remains readable.") == 1
        assert doc.markdown.count(f"Nested {panel} target text also remains readable.") == 1
    assert hidden_reads == [], "Computed-hidden nonrevealable frame branches cannot be content"
