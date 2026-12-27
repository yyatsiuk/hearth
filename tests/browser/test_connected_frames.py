"""Child documents stay in fixture Chrome, even in the native snapshot's string table."""

from pathlib import Path

import pytest
from tests.browser.test_connected_any_site import profile as profile  # noqa: PLC0414
from tests.browser.test_connected_read import browser_driver, cli_read, wait_connected
from tests.support.connected_update import stop_fixture_daemon
from tests.support.platform import needs_connected_browser

from conftest import PAGES, FixtureHandler
from hearth.config.daemon_paths import paths
from hearth.connected_browser.install import install
from hearth.daemon.lifecycle import ensure_running

pytestmark = [pytest.mark.browser, pytest.mark.connected, needs_connected_browser]

ARTICLE = """<title>Parent note</title><main><h1>Parent note</h1>
<p>The parent article keeps its text and <a href="/notes">link to the notes</a>.</p></main>"""


async def test_only_parent_leaves_chrome(
    profile: Path, fixture_server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Assemble the write marker at runtime so it exists only in the child document.
    frames = {
        "write": """<iframe></iframe><script>
            const child = frames[0].document;
            const mark = 'FRAME_' + 'PRIVATE_';
            child.open();
            child.write('<title>' + mark + 'title</title><p class="' + mark + 'class">'
                + mark + 'written</p>');
            child.close();
            </script>""",
        "blob": """<iframe></iframe><script>
            const blob = new Blob(['FRAME_' + 'PRIVATE_blob'], {type:'text/html'});
            document.querySelector('iframe').src = URL.createObjectURL(blob);
            </script>""",
        "srcdoc": '<iframe srcdoc="<p>FRAME_PRIVATE_inline</p>"></iframe>',
        "data": '<iframe src="data:text/html,FRAME_PRIVATE_data"></iframe>',
        "cross": f'<iframe src="{fixture_server.replace("127.0.0.1", "localhost")}'
        '/frame-private-child"></iframe>',
    }
    monkeypatch.setitem(PAGES, "/frame-private-child", "<p>FRAME_PRIVATE_cross</p>")
    for kind, frame in frames.items():
        monkeypatch.setitem(PAGES, "/frame-" + kind, ARTICLE + frame)
    extension = install(paths(), profile)
    try:
        await ensure_running()
        async with browser_driver(extension, profile, fixture_server) as driver:
            await driver.command("observeFrames")
            await driver.command("connect")
            await wait_connected()
            await driver.command("grant")
            for kind in frames:
                doc = await cli_read(f"{fixture_server}/frame-{kind}", connected=True)
                probe = await driver.command("frameReport")
                assert doc.ok and doc.title == "Parent note", (kind, doc.error, probe)
                assert "[link to the notes]" in doc.markdown
                assert "connected_browser_frames_omitted" in doc.diagnostics.warnings, kind
                assert probe["captures"] == [{"documents": 1, "marker": False}], (kind, probe)
                if kind == "write":
                    assert probe["children"] == ["parent URL"]
            text = await cli_read(fixture_server + "/raw.txt", connected=True)
            assert text.ok and text.markdown == "Raw text preserves\n  exact spacing.\n"
            for legacy, reason in (
                (False, "frame_isolation_failed"),
                (True, "capture_failed"),
            ):
                await driver.command("dropFrameRoot", legacy=legacy)
                refused = await cli_read(fixture_server + "/frame-write", connected=True)
                assert refused.error == f"Connected browser: {reason}"
                assert not (await driver.command("frameReport"))["captures"]
    finally:
        await stop_fixture_daemon()
    assert "/frame-private-child" not in FixtureHandler.hits
