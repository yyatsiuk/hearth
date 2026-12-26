"""A person uses the store copy's window: every step is a real click in a real Chrome.

The toolbar popup cannot be opened by a test, so "the small window" is popup.html in a tab of
its size. Chrome's permission prompt cannot be clicked either: Chrome's settings page records
the permission first, and the window's own request then gets it without a prompt.
"""

import asyncio
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from mcp.types import CallToolResult
from playwright.async_api import BrowserContext, Page, async_playwright, expect
from tests.browser.test_connected_any_site import profile as profile  # noqa: PLC0414
from tests.browser.test_connected_read import Handler
from tests.browser.test_connected_read import signed_in_site as signed_in_site  # noqa: PLC0414
from tests.browser.test_connected_store import ON, unpacked_id
from tests.browser.test_connected_window import store_copy
from tests.support.connected_update import stop_fixture_daemon
from tests.support.platform import needs_connected_browser

from hearth.config.daemon_paths import paths
from hearth.connected_browser.install import install
from hearth.daemon.client import ServiceClient
from hearth.daemon.lifecycle import ensure_running
from hearth.mcp import server as mcp_server

pytestmark = [pytest.mark.browser, pytest.mark.connected, needs_connected_browser]
WAIT_MS = 20_000


@dataclass
class Window:
    """The disposable Chrome, and what its window pages logged and asked for."""

    context: BrowserContext
    profile: Path
    store_id: str
    welcome: Page
    errors: list[str] = field(default_factory=list)
    requests: list[str] = field(default_factory=list)

    @property
    def base(self) -> str:
        return f"chrome-extension://{self.store_id}/"

    async def small(self) -> Page:
        page = await self.context.new_page()
        await page.set_viewport_size({"width": 360, "height": 600})
        await page.goto(self.base + "popup.html")
        return page

    async def settings_page(self, method: str, patterns: list[str]) -> None:
        """Chrome's own settings page records a site permission, as the person's yes would."""
        page = await self.context.new_page()
        await page.goto("chrome://extensions/")
        for pattern in patterns:
            await page.evaluate(
                f"""([id, pattern]) => new Promise((done, fail) =>
                  chrome.developerPrivate.{method}(id, pattern, () => chrome.runtime.lastError
                    ? fail(Error(chrome.runtime.lastError.message)) : done()))""",
                [self.store_id, pattern],
            )
        await page.close()

    def check(self) -> None:
        assert self.errors == []
        # The listener saw the window load its own files, so an empty list below means something.
        assert self.base + "popup.js" in self.requests
        assert [url for url in self.requests if not url.startswith(self.base)] == []


@asynccontextmanager
async def chrome(profile: Path) -> AsyncIterator[Window]:
    folder = store_copy(profile.parent)
    store_id = unpacked_id(folder)
    (paths().home / "config.toml").write_text(ON, encoding="utf-8")
    async with async_playwright() as playwright:
        context = await playwright.chromium.launch_persistent_context(
            profile,
            channel="chromium",
            headless=True,
            args=[f"--load-extension={folder}", "--use-mock-keychain"],
            ignore_default_args=["--disable-extensions"],
        )
        context.set_default_timeout(WAIT_MS)
        try:
            async with asyncio.timeout(20):
                while not (found := [p for p in context.pages if p.url.endswith("?welcome")]):  # noqa: ASYNC110
                    await asyncio.sleep(0.1)
            window = Window(context, profile, store_id, found[0])
            _listen(window)
            # The tab opened before anything listened to it, so it loads again.
            await window.welcome.reload()
            yield window
        finally:
            await context.close()
            await stop_fixture_daemon()


def _listen(window: Window) -> None:
    def ours(page: Page | None) -> bool:
        return page is not None and page.url.startswith(window.base)

    def logged(message: object) -> None:
        if message.type == "error" and ours(message.page):
            window.errors.append(message.text)

    def asked(request: object) -> None:
        if not request.service_worker and ours(request.frame.page):
            window.requests.append(request.url)

    window.context.on("console", logged)
    window.context.on("weberror", lambda error: window.errors.append(str(error.error)))
    window.context.on("request", asked)


async def hearth_is_installed(window: Window) -> None:
    install(paths(), window.profile, store_id=window.store_id)
    await ensure_running()


async def agent_read(url: str) -> CallToolResult:
    result = await mcp_server.server.call_tool("scrape", {"url": url, "browser": "connected"})
    assert isinstance(result, CallToolResult)
    return result


async def shows(page: Page, selector: str, text: str) -> None:
    await expect(page.locator(selector)).to_be_visible(timeout=WAIT_MS)
    await expect(page.locator(selector)).to_have_text(text, timeout=WAIT_MS)


async def current_step(page: Page, step: str) -> None:
    await expect(page.locator("#steps li.current")).to_have_attribute(
        "data-step", step, timeout=WAIT_MS
    )


async def allow_all_sites(window: Window) -> None:
    await window.settings_page("addHostPermission", ["http://*/*", "https://*/*"])
    await window.welcome.click("#allow-all-sites")


async def allow_sites(window: Window, small: Page, *origins: str) -> None:
    """The person chooses single sites in the small window."""
    patterns = [re.sub(r":\d+$", "", origin) + "/*" for origin in origins]
    await window.settings_page("addHostPermission", patterns)
    await small.click("#choose-sites")
    for origin in origins:
        if not await small.locator("#origin").is_visible():
            await small.click("#more-sites")
        await small.fill("#origin", origin)
        await small.click("#grant")
        await expect(small.locator("#sites li", has_text=origin)).to_be_attached()
    await small.click("#access .back")
    await expect(small.locator("#open-settings")).to_be_visible()


async def allow_from_the_card(window: Window, small: Page, origin: str) -> None:
    """The button beside a refused page asks Chrome at once for the site that was refused."""
    pattern = re.sub(r":\d+$", "", origin) + "/*"
    await expect(small.locator("#latest button")).to_be_visible(timeout=WAIT_MS)
    await window.settings_page("addHostPermission", [pattern])
    await small.evaluate(
        """() => { const ask = chrome.permissions.request.bind(chrome.permissions);
          chrome.permissions.request = value => { window.asked = value; return ask(value); }; }"""
    )
    await small.click("#latest button")
    await expect(small.locator("#latest button")).to_be_hidden(timeout=WAIT_MS)
    assert await small.evaluate("window.asked") == {"origins": [pattern]}
    state = await small.evaluate("chrome.runtime.sendMessage({type:'status'})")
    assert origin in state["origins"], state


async def daemon_connected(expected: bool) -> None:
    async with ServiceClient() as client, asyncio.timeout(20):
        while (await client.request("GET", "/v1/browser/status"))["connected"] is not expected:  # noqa: ASYNC110 - external process
            await asyncio.sleep(0.1)


async def test_the_welcome_page_moves_on_by_itself_and_shows_the_first_read(
    profile: Path, signed_in_site: str
) -> None:
    async with chrome(profile) as window:
        page = window.welcome
        await current_step(page, "1")
        await expect(page.locator("#step-command code")).to_have_text(
            re.compile(r"^uv tool install hearth-reader && hearth setup --from-store$")
        )
        await hearth_is_installed(window)
        # Nothing is clicked here: the page looks again by itself.
        await current_step(page, "2")
        await allow_all_sites(window)
        await current_step(page, "3")

        read = await agent_read(signed_in_site + "/frames")
        assert not read.is_error and "Session-only sentence" in read.content[0].text, read
        await shows(page, "#latest .what", "Read 127.0.0.1")
        await shows(page, "#latest .hint", "It works. You can close this page.")
        await expect(page.locator('#steps li[data-step="3"]')).to_have_class(re.compile("done"))

        small = await window.small()
        await shows(small, "#status", "Ready")
        await shows(small, "#latest .what", "Read 127.0.0.1")
        window.check()


async def test_pause_and_resume_by_clicking(profile: Path, signed_in_site: str) -> None:
    async with chrome(profile) as window:
        await hearth_is_installed(window)
        await current_step(window.welcome, "2")
        await allow_all_sites(window)
        small = await window.small()
        await shows(small, "#status", "Ready")
        await small.click("#disconnect")
        await shows(small, "#status", "Paused")
        await daemon_connected(False)
        hits = Handler.hits.count("/frames")
        refused = await agent_read(signed_in_site + "/frames")
        assert "Session-only sentence" not in refused.model_dump_json()
        assert Handler.hits.count("/frames") == hits
        await small.click("#connect")
        await shows(small, "#status", "Ready")
        await daemon_connected(True)
        window.check()


async def test_an_address_no_longer_allowed_is_shown_with_an_allow_button(
    profile: Path, signed_in_site: str
) -> None:
    other = signed_in_site.replace("127.0.0.1", "localhost")
    async with chrome(profile) as window:
        await hearth_is_installed(window)
        await current_step(window.welcome, "2")
        small = await window.small()
        await allow_sites(window, small, signed_in_site, other)

        # The person takes the site away while the agent's read of it is still open.
        read = asyncio.create_task(agent_read(signed_in_site + "/restart-hold"))
        try:
            assert await asyncio.to_thread(Handler.holding.wait, 20)
            await small.click(f'#sites button[aria-label="Remove {signed_in_site}"]')
            assert "Session-only sentence" not in (await read).model_dump_json()
        finally:
            Handler.release.set()
        await allow_from_the_card(window, small, signed_in_site)
        window.check()


async def test_a_site_the_agent_asked_for_can_be_allowed_and_then_read(
    profile: Path, signed_in_site: str
) -> None:
    second = signed_in_site.replace("127.0.0.1", "localhost")
    async with chrome(profile) as window:
        await hearth_is_installed(window)
        await current_step(window.welcome, "2")
        small = await window.small()
        # Nothing is allowed yet: the window says what was asked for and fills it in.
        refused = await agent_read(signed_in_site + "/frames")
        assert "is not allowed. Open Hearth" in refused.model_dump_json()
        assert "/frames" not in Handler.hits
        await shows(small, "#explain", f"Your agent asked for {signed_in_site}.")
        await small.click("#choose-sites")
        await expect(small.locator("#origin")).to_have_value(signed_in_site)
        await small.click("#access .back")
        await allow_sites(window, small, signed_in_site)
        assert (
            "Session-only sentence"
            in (await agent_read(signed_in_site + "/frames")).model_dump_json()
        )

        # With a site allowed, the next one is a card with its own button.
        await agent_read(second + "/frames")
        await allow_from_the_card(window, small, second)
        assert "Session-only sentence" in (await agent_read(second + "/frames")).model_dump_json()
        await shows(small, "#latest .what", "Read localhost")
        window.check()


async def test_a_redirect_to_a_site_not_allowed_names_the_second_site(
    profile: Path, signed_in_site: str
) -> None:
    second = signed_in_site.replace("127.0.0.1", "localhost")
    async with chrome(profile) as window:
        await hearth_is_installed(window)
        await current_step(window.welcome, "2")
        small = await window.small()
        await allow_sites(window, small, signed_in_site)
        read = await agent_read(signed_in_site + "/elsewhere")
        assert "Session-only sentence" not in read.model_dump_json()
        assert "/frames" not in Handler.hits
        await expect(small.locator("#latest .what")).to_contain_text("localhost")
        attempt = (await small.evaluate("chrome.runtime.sendMessage({type:'status'})"))[
            "lastAttempt"
        ]
        assert {key: value for key, value in attempt.items() if key != "at"} == {
            "host": "localhost",
            "ok": False,
            "reason": "not_allowed",
            "origin": second,
            "asked": "127.0.0.1",
        }
        await shows(small, "#latest .hint", "127.0.0.1 leads there.")
        await allow_from_the_card(window, small, second)
        window.check()
