import time
from pathlib import Path

import pytest
from tests.support.probe_site import serve

from conftest import FixtureHandler
from hearth.config import HostPolicy, Settings, SettleSettings
from hearth.engine import Engine
from hearth.engine.extract.distiller import distill
from hearth.engine.extract.markdown import to_markdown
from hearth.engine.snapshot.page import PageSnapshot, walk
from hearth.models import ScrapeOptions
from hearth.policy.gate import PolicyGate
from hearth.ports import Admission

pytestmark = pytest.mark.browser


@pytest.mark.parametrize(
    ("path", "needle"),
    [
        ("/article", "| alpha | 42 |"),
        ("/delayed", "Inserted after one second."),
        ("/spa", "Client rendered"),
        ("/scroll", "Lazy content arrived."),
        ("/shadow", "Shadow content survives."),
        ("/frame", "Iframe content survives."),
        ("/redirect", "Fixture article"),
        ("/renavigate", "Fixture article"),
    ],
)
async def test_rendered_pages(fixture_server: str, path: str, needle: str, tmp_path: Path) -> None:
    async with Engine() as engine:
        result = await engine.scrape_with_artifact(fixture_server + path)
    assert result.document.status == "ok", result.document.error
    assert getattr(result.document.diagnostics, "connected_ip_version", None) == 4
    assert needle in result.document.markdown
    assert result.snapshot is not None
    assert result.snapshot.root.rect is not None
    # In a window on Linux a scrollbar takes 15 of the points.
    assert 0 <= result.snapshot.root.rect.width - result.snapshot.viewport[0] <= 15
    result.snapshot.save(tmp_path / "page.zst")
    assert PageSnapshot.load(tmp_path / "page.zst") == result.snapshot
    if path == "/article":
        assert "A hidden detail survives." in result.document.markdown
        assert "A hidden tab survives." in result.document.markdown
        assert "Navigation noise" not in result.document.markdown
        assert result.document.meta["lang"] == "en"


async def test_chrome_is_honest_and_contexts_are_isolated(fixture_server: str) -> None:
    async with Engine() as engine:
        async with engine.browser.page() as page:
            await page.goto(fixture_server + "/article")
            assert await page.evaluate("navigator.webdriver") is True
            assert await page.evaluate("document.visibilityState") == "visible"
            await page.evaluate("localStorage.setItem('test', 'private')")
        async with engine.browser.page() as page:
            await page.goto(fixture_server + "/article")
            assert await page.evaluate("localStorage.getItem('test')") is None


@pytest.mark.parametrize(
    ("path", "kind", "tier", "needle"),
    [
        ("/paper.pdf", "pdf", "direct", "Fixture paper with real selectable text."),
        ("/download", "pdf", "browser", "Fixture paper with real selectable text."),
        ("/retry.pdf", "pdf", "browser", "Fixture paper with real selectable text."),
        ("/raw.txt", "text", "direct", "Raw text preserves\n  exact spacing."),
        ("/misleading.txt", "html", "browser", "| alpha | 42 |"),
    ],
)
async def test_resource_routing(
    fixture_server: str, path: str, kind: str, tier: str, needle: str
) -> None:
    async with Engine() as engine:
        doc = await engine.scrape(fixture_server + path)
    assert doc.status == "ok", doc.error
    assert doc.content_type == kind and doc.tier == tier
    assert needle in doc.markdown


async def test_challenge_and_timeout_are_values(fixture_server: str) -> None:
    async with Engine(Settings(settle=SettleSettings(challenge_max_s=0.5))) as engine:
        blocked = await engine.scrape(fixture_server + "/challenge")
        remembered = await engine.scrape(fixture_server + "/challenge")
        slow = await engine.scrape(fixture_server + "/slow", ScrapeOptions(timeout_s=0.1))
    assert blocked.status == "blocked" and blocked.block.kind == "cloudflare_challenge"
    assert blocked.markdown == ""
    assert remembered.cached and remembered.block.kind == "cloudflare_challenge"
    assert slow.status == "error" and slow.block.kind == "timeout"


@pytest.mark.parametrize(
    ("path", "kind"), [("/challenge", "cloudflare_challenge"), ("/vendor-check", "datadome")]
)
async def test_a_response_that_is_the_refusal_is_not_waited_out(
    fixture_server: str, path: str, kind: str
) -> None:
    # The default waits: 15 s for a challenge title, 2.5 s for a document still loading.
    async with Engine(Settings(browser_recovery={"enabled": False})) as engine:
        await engine.scrape(fixture_server + "/article")  # Chrome's start is not the read
        started = time.monotonic()
        doc = await engine.scrape(fixture_server + path, ScrapeOptions(fresh=True))
        took = time.monotonic() - started
    assert doc.status == "blocked" and doc.block and doc.block.kind == kind
    assert doc.markdown == "" and doc.diagnostics.settle_ms is None
    assert took < 2.0, took


async def test_browser_checks_redirect_before_following(fixture_server: str) -> None:
    checked = []

    class Gate(PolicyGate):
        async def allows(self, url: str) -> Admission:
            checked.append(url)
            return Admission(allowed=not url.endswith("/article"), reason="Denied redirect")

    hits = len(FixtureHandler.hits)
    async with Engine(gate=Gate()) as engine:
        doc = await engine.scrape(fixture_server + "/redirect")
    target = fixture_server + "/article"
    # The gate's own reason, then the redirect target it refused.
    assert doc.status == "error"
    assert doc.error == f"Denied redirect: the page redirected to {target}"
    # A refusal inside hearth is its policy's, never a network fault.
    assert doc.block and doc.block.kind == "policy_refused"
    assert "network" not in doc.block.suggestion.replace("not a network fault", "")
    # Checked before it was followed: the target was asked of the gate, never of the site.
    assert target in checked
    assert "/article" not in FixtureHandler.hits[hits:]


async def test_chrome_uses_only_the_main_document_for_retry_after() -> None:
    host = "127.0.0.1"
    # Force Chrome to perform the initial HTML read so HTTP cannot record the header first.
    settings = Settings(policy=(HostPolicy(host=host, retry_on_block=False),))
    with serve() as origin:
        for path in ("/maintenance", "/script.js"):
            origin.statuses[path] = 503
            origin.headers[path] = {"Retry-After": "3600"}
        origin.html["/maintenance"] = "<p>Under maintenance.</p>"
        origin.javascript["/script.js"] = "console.log('fixture');"
        origin.html["/article"] = (
            "<h1>Fixture article</h1><p>The records are available.</p>"
            '<script src="/script.js"></script>'
        )
        address = origin.url("/maintenance", host=host)
        async with Engine(settings) as engine:
            first = await engine.scrape(address)
            assert first.http_status == 503 and first.tier == "browser"
            repeat = await engine.scrape(address, ScrapeOptions(fresh=True))
            assert repeat.block and f"Address {address} asked to wait" in repeat.block.evidence
            assert (await engine.scrape(origin.url("/article", host=host))).ok
            assert (
                await engine.scrape(origin.url("/article", host=host), ScrapeOptions(fresh=True))
            ).ok
        assert len(origin.timestamps("/maintenance")) == 1
        assert origin.timestamps("/script.js")


@pytest.mark.parametrize("entry", ["/move", "/maintenance#table"], ids=["redirect", "fragment"])
async def test_main_document_status_and_retry_after_survive_navigation(entry: str) -> None:
    host = "127.0.0.1"
    settings = Settings(policy=(HostPolicy(host=host, retry_on_block=False),))
    with serve() as origin:
        origin.statuses.update({"/move": 302, "/maintenance": 503})
        origin.headers["/move"] = {"Location": "/maintenance", "Retry-After": "120"}
        origin.headers["/maintenance"] = {"Retry-After": "3600"}
        origin.html["/maintenance"] = "<h1 id='table'>Table under maintenance</h1>"
        address = origin.url("/maintenance", host=host)
        async with Engine(settings) as engine:
            read = await engine.scrape_with_artifact(origin.url(entry, host=host))
            assert read.document.http_status == 503
            assert read.snapshot and read.snapshot.headers["retry-after"] == "3600"
            paused = [address]
            if entry == "/move":
                paused.append(origin.url("/move", host=host))
            for url in paused:
                refused = await engine.scrape(url, ScrapeOptions(fresh=True, timeout_s=15))
                assert refused.block and f"Address {url} asked to wait" in refused.block.evidence
        assert len(origin.timestamps("/maintenance")) == 1
        assert len(origin.timestamps("/move")) == int(entry == "/move")


async def test_policy_can_forbid_retry_after_block(fixture_server: str) -> None:
    class Gate(PolicyGate):
        async def allows(self, url: str) -> Admission:
            return Admission(allowed=True, retry_on_block=False)

    async with Engine(gate=Gate()) as engine:
        doc = await engine.scrape(fixture_server + "/retry.pdf")
    assert doc.status == "blocked" and doc.tier == "direct"


@pytest.mark.parametrize(
    ("status", "expected"), [(404, "not_found"), (410, "not_found"), (500, "error")]
)
async def test_empty_error_status_survives_chrome_navigation_failure(
    fixture_server: str, status: int, expected: str
) -> None:
    async with Engine() as engine:
        result = await engine.scrape(f"{fixture_server}/empty/{status}")
    assert result.status == expected and result.http_status == status


async def test_cross_site_frame_requests_and_redirects_obey_policy(fixture_server: str) -> None:
    checked = []
    FixtureHandler.hits.clear()

    class Gate(PolicyGate):
        async def allows(self, url: str) -> Admission:
            checked.append(url)
            return Admission(allowed="/denied" not in url, reason="Private fixture endpoint")

    async with Engine(gate=Gate()) as engine:
        doc = await engine.scrape(fixture_server + "/cross-frame")
    assert doc.status == "ok", doc.error
    assert any("/denied" in url for url in checked)
    assert "/denied" not in FixtureHandler.hits
    assert "/denied-redirect" not in FixtureHandler.hits
    assert "/worker-public" in FixtureHandler.hits
    assert not any(path.startswith("/denied") for path in FixtureHandler.hits)
    assert "Cross-site child" in doc.markdown and "Child public content." in doc.markdown
    assert fixture_server.replace("127.0.0.1", "localhost") + "/child-link" in doc.links


async def test_excessive_dom_depth_retains_deepest_content(fixture_server: str) -> None:
    async with Engine() as engine:
        result = await engine.scrape(fixture_server + "/deep")
    assert result.status == "ok", result.error
    assert result.markdown == "Deep content"


async def test_scrolled_text_survives_hiding_again_and_snapshot_replay(fixture_server: str) -> None:
    async with Engine() as engine:
        result = await engine.scrape_with_artifact(fixture_server + "/scroll-reveal")
    assert result.document.status == "ok", result.document.error
    assert "The story becomes visible" in result.document.markdown
    assert "permanently invisible" not in result.document.markdown
    assert result.snapshot
    story = next(n for n in walk(result.snapshot.root) if n.attrs.get("id") == "story")
    assert story.styles["opacity"] == "0" and story.was_visible
    replay = PageSnapshot.from_json(result.snapshot.to_json())
    assert to_markdown(distill(replay).tree) == result.document.markdown
