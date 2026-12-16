"""Kept cookies survive real Chrome, while cached pages and workers do not."""

import asyncio
import os

import pytest
from tests.support.probe_site import serve

from hearth.config import BrowserSettings, HostPolicy, Settings, paths
from hearth.egress.bridge import ProxyBridge
from hearth.engine.challenge import browser
from hearth.engine.challenge.profiles import acquire_profile
from hearth.engine.challenge.reader import read_with_artifact
from hearth.models import ScrapeOptions
from hearth.policy.gate import PolicyGate
from hearth.system.spawn import python_environment, python_executable

pytestmark = pytest.mark.browser
ARTICLE = (
    "<title>Persistent fixture</title><main><h1>Persistent fixture</h1>"
    + (
        "<p>This synthetic engineering article explains queues, request deadlines and clean "
        "shutdown. Every example contains enough content to verify a complete read without "
        "depending on any external website or signed-in account.</p>" * 6
    )
    + "</main>"
)


async def read(url: str, mode: str = "headless"):
    settings = Settings(browser={"mode": mode}, browser_recovery={"profile": "persistent"})
    return (
        await read_with_artifact(
            url, budget_s=20, settings=settings, gate=PolicyGate(settings), options=ScrapeOptions()
        )
    ).document


@pytest.mark.parametrize("mode", ["headless", "auto"])
async def test_warm_cookie_and_fresh_network_content(mode):
    with serve() as site:
        url = site.url("/article", host="127.0.0.1")
        site.headers["/article"] = {"Cache-Control": "public, max-age=86400, immutable"}
        site.html["/article"] = (
            ARTICLE + '<script>document.cookie="kept=yes; Path=/; Max-Age=3600";</script>'
        )
        first = await read(url, mode)
        assert first.ok, first.model_dump()
        assert first.meta["recovery_profile"] == "kept_new"
        (profile,) = paths().chrome_profiles.glob("hearth-keep-*" + "[0-9a-f]")
        assert profile.is_dir()
        files = [str(p.relative_to(profile)) for p in profile.rglob("*") if p.is_file()]
        assert any(name.endswith("Cookies") for name in files), files
        assert not any("Service Worker" in name or "Cache" in name for name in files)

        # A planted stale port must not be used even if another listener now owns it.
        connected = asyncio.Event()

        async def decoy(_reader, writer):
            connected.set()
            writer.close()
            await writer.wait_closed()

        async with await asyncio.start_server(decoy, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            (profile / "DevToolsActivePort").write_text(
                f"{port}\n/devtools/browser/decoy\n", encoding="utf-8"
            )
            site.html["/article"] = ARTICLE.replace("Persistent fixture", "Changed network content")
            second = await read(url, mode)
            assert second.ok and "Changed network content" in second.markdown, second.model_dump()
            assert second.meta["recovery_profile"] == "warm"
            assert not connected.is_set()
        hits = [headers for path, headers in site.requests if path == "/article"]
        assert len(hits) == 2
        assert "kept=yes" in hits[1].get("Cookie", "")
        assert not hits[1].get("If-None-Match") and not hits[1].get("Cache-Control")
        deleted, busy = await browser.reset_profiles()
        assert (deleted, busy) == (1, 0)
        third = await read(url, mode)
        assert third.meta["recovery_profile"] == "kept_new"
        hits = [headers for path, headers in site.requests if path == "/article"]
        assert not hits[-1].get("Cookie")


async def test_reset_skips_busy_profile():
    with acquire_profile(paths().chrome_profiles, "a" * 64) as lease:
        lease.prepare()
        assert await browser.reset_profiles() == (0, 1)
        assert lease.path.exists()
    assert await browser.reset_profiles() == (1, 0)


@pytest.mark.parametrize("mode", ["headless", "auto"])
async def test_cookie_flush_is_reliable_across_twenty_launches(mode):
    with serve() as site:
        url = site.url("/article", host="127.0.0.1")
        site.html["/article"] = (
            ARTICLE + '<script>document.cookie="kept=yes; Path=/; Max-Age=3600";</script>'
        )
        assert (await read(url, mode)).ok
        for _ in range(20):
            result = await read(url, mode)
            assert result.ok and result.meta["recovery_profile"] == "warm"
            hits = [headers for path, headers in site.requests if path == "/article"]
            assert "kept=yes" in hits[-1].get("Cookie", "")


async def test_registered_worker_is_removed_before_the_next_launch():
    with serve() as site:
        url = site.url("/article", host="127.0.0.1")
        site.html["/article"] = ARTICLE + (
            "<script>navigator.serviceWorker.register('/worker.js')"
            ".then(() => navigator.serviceWorker.ready).then(() => fetch('/registered'));</script>"
        )
        site.html["/registered"] = "ready"
        site.javascript["/worker.js"] = (
            "self.addEventListener('install', e => self.skipWaiting());"
            "self.addEventListener('activate', e => e.waitUntil(clients.claim()));"
            "self.addEventListener('fetch', e => {"
            "if(new URL(e.request.url).pathname === '/article') "
            "e.respondWith(new Response('<main>Stale worker response</main>',"
            "{headers:{'Content-Type':'text/html'}}));});"
        )
        assert (await read(url)).ok
        assert site.timestamps("/registered"), "The fixture never registered a service worker"
        site.html["/article"] = ARTICLE.replace("Persistent fixture", "New network article")
        second = await read(url)
        assert second.ok and "New network article" in second.markdown
        assert "Stale worker" not in second.markdown
        assert len(site.timestamps("/article")) == 2
        assert len(site.timestamps("/worker.js")) == 1


async def test_cancelled_read_discards_kept_profile(fixture_server):
    settings = Settings(browser_recovery={"profile": "persistent"})
    task = asyncio.create_task(
        read_with_artifact(
            fixture_server + "/delayed",
            budget_s=30,
            delay_s=20,
            settings=settings,
            gate=PolicyGate(settings),
            options=ScrapeOptions(),
        )
    )
    await asyncio.sleep(2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not [p for p in paths().chrome_profiles.glob("hearth-keep-*") if p.is_dir()]


async def test_next_owner_reaps_crashed_owner_chrome():
    key = "d" * 64
    code = """
import asyncio, sys
from hearth.config import BrowserSettings, Settings
from hearth.policy.gate import PolicyGate
from hearth.egress.bridge import ProxyBridge
from hearth.engine.challenge.browser import open_recovery_browser
async def main():
    async with ProxyBridge(PolicyGate(Settings())) as bridge:
        async with open_recovery_browser(bridge.proxy, settings=BrowserSettings(mode='headless'),
                                         profile_key=sys.argv[1]) as browser:
            browser.retain_profile()
            print('ready', flush=True)
            await asyncio.Future()
asyncio.run(main())
"""
    child = await asyncio.create_subprocess_exec(
        python_executable(),
        "-c",
        code,
        key,
        stdout=asyncio.subprocess.PIPE,
        env={**os.environ, **python_environment()},
    )
    try:
        assert child.stdout is not None
        assert (await asyncio.wait_for(child.stdout.readline(), 20)).rstrip() == b"ready"
        with acquire_profile(paths().chrome_profiles, key) as busy:
            assert busy.kind == "fresh_busy"
        child.kill()
        await asyncio.wait_for(child.wait(), 2)
        inspector = browser._OwnedLaunch()
        inspector._profile = paths().chrome_profiles / f"hearth-keep-{key}"
        old_pid = await inspector._profile_pid()
        assert old_pid is not None
        async with (
            ProxyBridge(PolicyGate(Settings())) as bridge,
            browser.open_recovery_browser(
                bridge.proxy, settings=BrowserSettings(mode="headless"), profile_key=key
            ) as replacement,
        ):
            assert replacement.lease is not None and replacement.lease.kind == "kept_new"
            replacement.retain_profile()
            new_pid = await inspector._profile_pid()
            assert new_pid is not None and new_pid != old_pid
        assert await inspector._profile_pid() is None
        assert await browser.reset_profiles() == (1, 0)
    finally:
        if child.returncode is None:
            child.kill()
            await child.wait()
        await browser.reset_profiles()


async def test_kept_cookie_cannot_override_a_new_host_deny():
    async def resolve(host):
        assert host == "example-forum.com"
        return ("127.0.0.1",)

    with serve() as site:
        url = site.url("/article", host="example-forum.com")
        site.html["/article"] = ARTICLE
        settings = Settings(browser_recovery={"profile": "persistent"})
        first = await read_with_artifact(
            url,
            budget_s=20,
            settings=settings,
            gate=PolicyGate(settings, resolver=resolve),
            options=ScrapeOptions(),
        )
        assert first.document.ok and first.document.meta["recovery_profile"] == "kept_new"
        before = len(site.timestamps("/article"))
        denied = Settings(
            browser_recovery={"profile": "persistent"},
            policy=(HostPolicy(host="example-forum.com", deny=True),),
        )
        second = await read_with_artifact(
            url,
            budget_s=20,
            settings=denied,
            gate=PolicyGate(denied, resolver=resolve),
            options=ScrapeOptions(),
        )
        assert not second.document.ok
        assert len(site.timestamps("/article")) == before
