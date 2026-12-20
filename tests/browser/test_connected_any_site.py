"""User-selected access on a persistent unpacked install in a disposable Chrome."""

import asyncio
import os
import shutil
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from tests.browser.test_connected_read import Handler, browser_driver, cli_read, wait_connected
from tests.browser.test_connected_read import signed_in_site as signed_in_site  # noqa: PLC0414
from tests.support.connected_update import stop_fixture_daemon
from tests.support.platform import need_fixture_chrome, needs_connected_browser

from hearth.config.daemon_paths import paths
from hearth.connected_browser.install import install
from hearth.daemon.client import ServiceClient
from hearth.daemon.lifecycle import ensure_running
from hearth.engine.ladder.signed_in import MET_CHECK
from hearth.models import ScrapeOptions
from hearth.tools.requests import BatchRequest

pytestmark = [pytest.mark.browser, pytest.mark.connected, needs_connected_browser]
MODE = '[connected_any_site]\nenabled = true\nallow_protected = ["127.0.0.1"]\n'


@pytest.fixture
def profile(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    need_fixture_chrome()
    with tempfile.TemporaryDirectory(prefix="hcw-", dir=os.environ["TMPDIR"]) as directory:
        root = Path(directory).resolve()
        monkeypatch.setenv("HEARTH_HOME", str(root / "home"))
        (root / "home").mkdir(mode=0o700)
        chrome = root / f"chrome-{root.name}"
        chrome.mkdir(mode=0o700)
        yield chrome


async def wait_broad(build: str) -> dict:
    async with ServiceClient() as client, asyncio.timeout(45):
        while True:
            state = await client.request("GET", "/v1/browser/status")
            if (
                state.get("any_site_active")
                and state["worker_build"] == state["manifest_build"] == build
            ):
                return state
            await asyncio.sleep(0.1)


async def test_resource_policy_hostname_boundaries() -> None:
    if not shutil.which("node"):
        pytest.skip("The extension policy test requires Node")
    probe = await asyncio.create_subprocess_exec(
        "node", "tests/support/connected_resource_policy.mjs"
    )
    assert await probe.wait() == 0


async def test_update_reads_previously_ungranted_host(profile: Path, signed_in_site: str) -> None:
    config = paths().home / "config.toml"
    extension = install(paths(), profile)
    other = signed_in_site.replace("127.0.0.1", "localhost")
    try:
        await ensure_running()
        async with browser_driver(extension, profile, signed_in_site) as driver:
            await driver.command("connect")
            await wait_connected()
            await driver.command("grant", origin=other)
            before = await driver.command("registration")
            assert before["origins"] == [other] and before["hostAccess"] == ["http://localhost/*"]
            refused = await cli_read(signed_in_site + "/frames", connected=True)
            assert not refused.ok
            # A different, unanswered old request must never become a durable per-site grant.
            await driver.command("unansweredGrant")
            config.write_text(MODE, encoding="utf-8")
            install(paths())
            build = (extension.parent / "build").read_text(encoding="utf-8")
            state = await wait_broad(build)
            assert state["origins"] == [other] and state["kept"]
            # No driver commands between staging and reading the previously ungranted host.
            after = await cli_read(signed_in_site + "/frames", connected=True)
            assert after.ok and "Session-only sentence" in after.markdown
            assert "FRAME_MUST_NOT_LEAK" not in after.model_dump_json()
            registration = await driver.command("registration")
            assert {"http://*/*", "https://*/*"}.issubset(registration["hostAccess"])
            assert registration["origins"] == [other]
            await driver.command("openPopup")
            await driver.command("setupLine", text="Connected, reading any site")
            config.write_text("[connected_any_site]\nenabled = false\n", encoding="utf-8")
            async with ServiceClient() as client:
                state = await client.request("GET", "/v1/browser/status")
                assert not state["any_site_active"]
            assert not (await cli_read(signed_in_site + "/frames", connected=True)).ok
    finally:
        await stop_fixture_daemon()


@pytest.mark.parametrize("any_site", [True, False])
async def test_stylesheets_in_an_empty_profile(
    profile: Path, signed_in_site: str, any_site: bool
) -> None:
    config = MODE if any_site else "[connected_any_site]\n"
    (paths().home / "config.toml").write_text(
        config + 'also_protect = ["localhost"]\n', encoding="utf-8"
    )
    extension = install(paths(), profile)
    try:
        await ensure_running()
        async with browser_driver(extension, profile, signed_in_site) as driver:
            if any_site:
                await wait_broad((extension.parent / "build").read_text(encoding="utf-8"))
            else:
                await driver.command("connect")
                await wait_connected()
                await driver.command("grant", origin=signed_in_site)
            doc = await cli_read(signed_in_site + "/style-policy", connected=True)
            assert doc.ok and "Two stylesheets" in doc.markdown
            assert "/ordinary.css" in Handler.hits and "/alias.css" not in Handler.hits
            if not any_site:
                await driver.command(
                    "grant", origin=signed_in_site.replace("127.0.0.1", "localhost")
                )
                assert (await cli_read(signed_in_site + "/style-policy", connected=True)).ok
                assert "/alias.css" in Handler.hits
    finally:
        await stop_fixture_daemon()


async def test_ordinary_account_pages_in_fresh_any_site_profile(
    profile: Path, signed_in_site: str
) -> None:
    config = paths().home / "config.toml"
    config.write_text(MODE + 'also_protect = ["localhost"]\ntotal_per_hour = 4\n', encoding="utf-8")
    extension = install(paths(), profile)
    try:
        await ensure_running()
        async with browser_driver(extension, profile, signed_in_site) as driver:
            state = await wait_broad((extension.parent / "build").read_text(encoding="utf-8"))
            assert state["origins"] == [] and state["kept"]
            await driver.command("seed", url=signed_in_site + "/seed")
            alias = signed_in_site.replace("127.0.0.1", "localhost")
            protected = await cli_read(alias + "/frames", connected=True)
            assert not protected.ok and "Protected host" in (protected.error or "")
            assert "/frames" not in Handler.hits
            for route, expected in (
                ("/protected", "connected_login_fallback"),
                ("/subscription", "connected_subscription_read"),
                ("/preview", "connected_subscription_preview"),
            ):
                result = await cli_read(signed_in_site + route, connected=False)
                assert result.ok and result.tier == "connected_browser", (route, result)
                assert expected in result.diagnostics.warnings
                if route != "/preview":
                    assert "Session-only sentence" in result.markdown
                assert "MUST_NOT_LEAK" not in result.model_dump_json()
            assert "/preview profile" in Handler.hits and "/subscription profile" in Handler.hits
            # A plain 403 of the public reader is tried once through the profile, which is
            # refused too: the public result stands and no pass is asked for.
            document = await cli_read(signed_in_site + "/refused", connected=False)
            assert document.http_status == 403 and document.status == "blocked"
            assert Handler.hits.count("/refused profile") == 1
            assert MET_CHECK in document.diagnostics.warnings
            assert document.block and "pass it" not in document.block.suggestion
            # The automatic budget is spent. An explicit read still works and clears the
            # remembered refusal so the next automatic call exercises the hourly ceiling.
            assert (await cli_read(signed_in_site + "/protected", connected=True)).ok
            limited = await cli_read(signed_in_site + "/email-login", connected=False)
            assert not limited.ok and any("total_limit" in w for w in limited.diagnostics.warnings)
    finally:
        await stop_fixture_daemon()


async def test_batch_retries_caller_urls_through_disposable_chrome(
    profile: Path, signed_in_site: str
) -> None:
    (paths().home / "config.toml").write_text(MODE, encoding="utf-8")
    extension = install(paths(), profile)
    urls = tuple(signed_in_site + route for route in ("/protected", "/refused", "/email-login"))
    try:
        await ensure_running()
        async with browser_driver(extension, profile, signed_in_site) as driver:
            await wait_broad((extension.parent / "build").read_text(encoding="utf-8"))
            await driver.command("seed", url=signed_in_site + "/seed")
            async with ServiceClient() as client:
                docs = await client.batch(
                    BatchRequest(
                        cwd=str(Path.cwd()), urls=urls, options=ScrapeOptions(fallback=False)
                    )
                )
            assert [doc.url for doc in docs] == list(urls)
            for doc in (docs[0], docs[2]):
                assert doc.ok and doc.tier == "connected_browser"
                assert "Session-only sentence" in doc.markdown
                assert "MUST_NOT_LEAK" not in doc.model_dump_json()
            assert docs[1].http_status == 403 and MET_CHECK in docs[1].diagnostics.warnings
            assert Handler.hits.count("/refused profile") == 1
            assert Handler.protected_sessions == [False, True]
    finally:
        await stop_fixture_daemon()


async def test_a_get_form_check_navigates_and_a_post_form_stays(
    profile: Path, signed_in_site: str
) -> None:
    (paths().home / "config.toml").write_text(MODE, encoding="utf-8")
    extension = install(paths(), profile)
    try:
        await ensure_running()
        async with browser_driver(extension, profile, signed_in_site):
            await wait_broad((extension.parent / "build").read_text(encoding="utf-8"))
            solved = await cli_read(signed_in_site + "/js-check", connected=True)
            assert solved.ok and "Session-only sentence" in solved.markdown, solved.model_dump()
            assert "/js-check solved" in Handler.hits
            posted = await cli_read(signed_in_site + "/post-form", connected=True)
            assert posted.ok and "Session-only sentence" in posted.markdown, posted.model_dump()
            assert "POST:/post-form" not in Handler.hits
    finally:
        await stop_fixture_daemon()
