from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from hearth.config import Settings
from hearth.config.daemon_paths import paths
from hearth.connected_browser import presence, quota
from hearth.connected_browser.cli import app
from hearth.connected_browser.install import install, installation_state, stage_path
from hearth.connected_browser.protocol import BuildReport, Hello, Profile, SiteAccess
from hearth.connected_browser.service import ConnectedBrowser
from hearth.connected_browser.status import UNSUPPORTED, details, render
from hearth.daemon.client import ServiceClient
from hearth.models import ScrapeOptions
from hearth.output.document import render_document
from hearth.policy.gate import PolicyGate
from hearth.setup import doctor
from tests.support.platform import needs_connected_browser

SITE = "https://example-forum.com"


@needs_connected_browser
def test_status_tracks_native_installation_without_assuming_chrome_loaded_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path / "home"))
    settings = Settings(
        connected_check_fallback={"origins": [SITE]},
        connected_product_pages=[
            {"origin": SITE, "layout": "amazon", "automatic_reads_per_hour": 3}
        ],
    )
    browser = ConnectedBrowser(PolicyGate(settings))
    layout = paths()
    ledger = layout.home / "connected-reads.sqlite3"
    offline = details(settings, browser.status())
    assert "not installed" in render(offline) and "hearth browser install" in render(offline)
    assert "visitor check" in render(offline) and "amazon product pages" in render(offline)
    assert "this hour: 3" in render(offline) and not ledger.exists()
    chrome = tmp_path / "fixture"
    chrome.mkdir(mode=0o700)
    extension = install(layout, chrome)
    staged = details(settings, browser.status())
    assert staged["installation"] == "staged" and staged["extension_loaded"] is None
    assert "Load unpacked" in render(staged)
    assert quota.reserve(ledger, SITE, 3)
    browser.connect(Hello(version=1, connected=True, origins=(SITE,)))
    online = details(settings, browser.status())
    assert online["idle_expires_at"] and online["extension_loaded"] is True
    assert f"Granted origins: {SITE}" in render(online) and "this hour: 2" in render(online)
    (extension / "background.js").unlink()
    assert installation_state(layout) == "incomplete"


@needs_connected_browser
async def test_doctor_only_warns_for_listed_sites_without_a_profile() -> None:
    assert await doctor._connected_warning(Settings(), False) is None
    settings = Settings(
        connected_browser={"login_fallback_origins": [SITE]},
        connected_check_fallback={"origins": [SITE]},
    )
    note = await doctor._connected_warning(settings, False)
    assert note and note.passed and note.warning
    report = doctor.DoctorReport(checks=(note,), exit_code=0)
    line = doctor.render_doctor(report)
    assert line.startswith("WARN Connected browser: 1 listed") and "hearth browser install" in line


def test_status_rolling_hour_matches_reservation_cutoff(tmp_path: Path) -> None:
    ledger = tmp_path / "quota.db"
    for when in (100, 200):
        assert quota.reserve(ledger, SITE, 2, lambda when=when: when)
    assert quota.counts(ledger, lambda: 3699)[quota.origin_key(SITE)] == 2
    assert quota.counts(ledger, lambda: 3700)[quota.origin_key(SITE)] == 1


@pytest.mark.parametrize("login", [False, True])
def test_status_names_the_missing_check_limit_and_counts_only_enabled_fallbacks(
    login: bool,
) -> None:
    settings = Settings(
        connected_browser={"login_fallback_origins": [SITE] if login else []},
        connected_check_fallback={"origins": [SITE]},
    )
    line = next(
        line
        for line in render(
            details(settings, ConnectedBrowser(PolicyGate(settings)).status())
        ).splitlines()
        if SITE in line
    )
    assert "visitor check disabled" in line
    assert "[[connected_read_limits]]" in line and "[[connected_product_pages]]" in line
    assert f"this hour: {'unlimited' if login else 0}" in line


async def test_native_suggestions_combine_all_config_lists_without_granting_a_site() -> None:
    settings = Settings(
        connected_browser={"login_fallback_origins": [SITE, "https://login.example"]},
        connected_check_fallback={"origins": [SITE]},
        connected_product_pages=[{"origin": "https://products.example", "layout": "amazon"}],
        connected_read_limits=[{"origin": "https://limited.example"}],
    )
    browser = ConnectedBrowser(PolicyGate(settings))
    session = browser.connect(Hello(version=1, connected=True))
    assert await browser.next_command(session, suggest_sites=True) == {
        "type": "configured_sites",
        "origins": tuple(
            sorted(
                [
                    SITE,
                    "https://login.example",
                    "https://products.example",
                    "https://limited.example",
                ]
            )
        ),
    }
    assert not browser.status()["origins"]


@needs_connected_browser
async def test_connected_without_a_grant_names_same_action_in_status_and_refused_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path / "home"))
    settings = Settings()
    browser = ConnectedBrowser(PolicyGate(settings))
    chrome = tmp_path / "chrome"
    chrome.mkdir(mode=0o700)
    install(paths(), chrome)
    browser.connect(Hello(version=1, connected=True))
    state = details(settings, browser.status())
    refused = await browser.scrape(SITE + "/page", ScrapeOptions())
    assert "click Allow" in state["next_step"] and "Add site" in state["next_step"]
    assert state["next_step"] in refused.error and SITE in refused.error


@needs_connected_browser
def test_keepalive_status_uses_current_browser_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The suite's home sits under /tmp, a symlink on macOS, which the installer refuses.
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path / "home"))
    settings = Settings(connected_keepalive={"enabled": True})
    browser = ConnectedBrowser(PolicyGate(settings))
    layout = paths()
    chrome = tmp_path / "fixture"
    chrome.mkdir(mode=0o700)
    install(layout, chrome)

    def line() -> str:
        return render(details(settings, browser.status()))

    assert "Chrome is not running" in line() and "Start Chrome" in line()
    monkeypatch.setattr(presence, "chrome_instance", lambda stage: "fixture-instance")
    assert "has not checked in" in line() and "enable Hearth" in line()
    (stage_path(layout) / "before-keepalive").touch()
    assert "predates keepalive" in line() and "Restart Chrome once" in line()
    presence.record("install_startup")
    assert "Enable Connect when Chrome starts" in line()
    presence.record("paused")
    assert "owner disconnected" in line()
    monkeypatch.setattr(presence, "chrome_instance", lambda stage: "new-instance")
    assert "owner disconnected" not in line()


@needs_connected_browser
async def test_doctor_and_status_report_kept_profile_without_fallback_sites(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The suite's home sits under /tmp, a symlink on macOS, which the installer refuses.
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path / "home"))
    settings = Settings(connected_keepalive={"enabled": True})
    browser = ConnectedBrowser(PolicyGate(settings))
    chrome = tmp_path / "fixture"
    chrome.mkdir(mode=0o700)
    install(paths(), chrome)
    session = browser.connect(Hello(version=1, connected=True), resumable=True)
    await browser.event(session, Profile(type="profile", startup=True))
    state = details(settings, browser.status())

    async def enter(client: ServiceClient) -> ServiceClient:
        return client

    async def request(client: ServiceClient, method: str, route: str) -> dict[str, object]:
        assert (method, route) == ("GET", "/v1/browser/status")
        return state

    monkeypatch.setattr(ServiceClient, "__aenter__", enter)
    monkeypatch.setattr(ServiceClient, "request", request)
    note = await doctor._connected_warning(settings, True)
    assert note and note.passed and not note.warning
    assert "Kept connected by [connected_keepalive]" in note.detail
    assert note.detail in render(state) and state["idle_expires_at"] is None


@needs_connected_browser
def test_disconnected_any_site_status_names_the_selected_mode_and_remedy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path / "home"))
    settings = Settings(connected_any_site={"enabled": True})
    chrome = tmp_path / "fixture"
    chrome.mkdir(mode=0o700)
    install(paths(), chrome)
    line = render(details(settings, ConnectedBrowser(PolicyGate(settings)).status()))
    assert "Any-site mode is on. Chrome is not running" in line and "Start Chrome" in line


@needs_connected_browser
def test_access_toggle_preserves_other_settings_and_fingerprint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner  # noqa: PLC0415

    from hearth.connected_browser import cli as browser_cli  # noqa: PLC0415

    home = tmp_path / "hearth"
    home.mkdir()
    chrome = tmp_path / "chrome"
    chrome.mkdir()
    monkeypatch.setenv("HEARTH_HOME", str(home))
    config = home / "config.toml"
    config.write_text(
        "# keep this\n[connected_any_site]\nper_origin_per_hour = 12 # my cap\n", encoding="utf-8"
    )
    original_hash = Settings().policy_hash

    async def no_daemon() -> None:
        pass

    monkeypatch.setattr(browser_cli, "_start_if_absent", no_daemon)
    monkeypatch.setattr(browser_cli, "_disconnect_if_running", no_daemon, raising=False)
    runner = CliRunner()
    enabled = runner.invoke(
        browser_cli.app, ["access", "on", "--chrome-user-data-dir", str(chrome)]
    )
    assert enabled.exit_code == 0, enabled.output
    assert "Load unpacked" in enabled.output
    assert Settings().connected_any_site.enabled
    assert Settings().policy_hash == original_hash
    assert installation_state(paths()) == "staged"
    assert "host_permissions" in (stage_path(paths()) / "extension/manifest.json").read_text(
        encoding="utf-8"
    )

    disabled = runner.invoke(browser_cli.app, ["access", "off"])
    assert disabled.exit_code == 0, disabled.output
    assert not Settings().connected_any_site.enabled
    assert installation_state(paths()) == "missing"
    assert Settings().connected_any_site.per_origin_per_hour == 12
    assert "# keep this" in config.read_text(encoding="utf-8") and "# my cap" in config.read_text(
        encoding="utf-8"
    )


@pytest.mark.parametrize("any_site", [False, True])
@needs_connected_browser
async def test_running_extension_without_resource_filter_explains_the_upgrade(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, any_site: bool
) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path / "home"))
    chrome = tmp_path / "fixture"
    chrome.mkdir(mode=0o700)
    settings = Settings(connected_any_site={"enabled": any_site})
    install(paths(), chrome, any_site=any_site)
    browser = ConnectedBrowser(PolicyGate(settings))
    session = browser.connect(Hello(version=1, connected=True, origins=(SITE,)))
    if any_site:
        await browser.event(session, SiteAccess(type="site_access", all_hosts=True))
    await browser.event(session, BuildReport(type="build", running="a" * 64))
    state = details(settings, browser.status())
    assert not state["any_site_active"]

    async def enter(client: ServiceClient) -> ServiceClient:
        return client

    async def request(client: ServiceClient, method: str, route: str) -> dict[str, object]:
        assert (method, route) == ("GET", "/v1/browser/status")
        return state

    monkeypatch.setattr(ServiceClient, "__aenter__", enter)
    monkeypatch.setattr(ServiceClient, "request", request)
    line = render(state)
    assert "older extension" in line and "hearth browser install" in line
    assert "reload" in line and "chrome://extensions" in line
    assert "Connected, reading any site" not in line
    note = await doctor._connected_warning(settings, True)
    assert note and note.warning and note.detail in line
    failed = await browser.scrape(SITE, ScrapeOptions(timeout_s=1))
    assert failed.status == "blocked" and failed.error == note.detail
    reply = render_document(failed)
    assert (
        "Evidence: Chrome is running an older extension.\nNext step: Run hearth browser install."
        in reply
    )
    assert "then retry." in reply and "Do not retry" not in reply
    assert browser._commands.empty()

    await browser.close()
    browser.connect(Hello(version=1, connected=True))
    denied = await browser.scrape(SITE, ScrapeOptions(timeout_s=1))
    assert denied.status == "blocked" and "Do not retry with this tool" in render_document(denied)


async def test_windows_says_plainly_that_reads_through_chrome_are_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for module in ("connected_browser.status", "connected_browser.install", "setup.doctor"):
        monkeypatch.setattr(f"hearth.{module}.sys", SimpleNamespace(platform="win32"))
    # A config.toml copied from a Mac can list sites and turn any-site mode on.
    settings = Settings(
        connected_check_fallback={"origins": [SITE]}, connected_any_site={"enabled": True}
    )
    note = await doctor._connected_warning(settings, False)
    assert note and note.warning and UNSUPPORTED in note.detail
    state = details(settings, ConnectedBrowser(PolicyGate(settings)).status())
    assert UNSUPPORTED in render(state) and "hearth browser" not in render(state)
    result = CliRunner().invoke(app, ["access", "on"])
    assert result.exit_code == 2 and "browser needs macOS or Linux" in result.output
    assert isinstance(result.exception, SystemExit)
    read = await ConnectedBrowser(PolicyGate(settings)).scrape(
        SITE, ScrapeOptions(), automatic=False
    )
    assert read.error and UNSUPPORTED in read.error
