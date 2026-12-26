import asyncio
from pathlib import Path

import pytest
from pydantic import ValidationError

from hearth.config import Settings, hearth_home
from hearth.connected_browser import quota
from hearth.connected_browser.fallback import after_login
from hearth.connected_browser.protocol import Authorize, Capture, Failure, Hello
from hearth.connected_browser.service import ConnectedBrowser
from hearth.models import BlockInfo, ScrapeOptions
from hearth.policy.gate import PolicyGate
from tests.support.fake_engine import page
from tests.support.platform import needs_connected_browser

ORIGIN = "https://example-forum.com"
OTHER = "https://other.example-forum.com"
URL = ORIGIN + "/items/blue"


def settings(**entry: object) -> Settings:
    return Settings(
        connected_read_limits=[{"origin": ORIGIN, "path_prefixes": ["/items/"], **entry}],
        connected_browser={"login_fallback_origins": [ORIGIN]},
    )


@pytest.mark.parametrize(
    "entry",
    [
        {"origin": ORIGIN + "/items"},
        {"origin": "*.example-forum.com"},
        {"path_prefixes": []},
        {"path_prefixes": ["/items/../account"]},
        {"path_prefixes": ["/items%2faccount"]},
        {"path_prefixes": ["/items*"]},
        {"automatic_reads_per_hour": -1},
    ],
)
def test_invalid_limit_rejected_at_load(entry: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        settings(**entry)


@pytest.mark.parametrize(
    "suffix",
    [
        "/orders",
        "/items-old",
        "/items/%2e%2e/orders",
        "/items/%252faccount",
        "/items/blue#/orders",
        "/items/blue?view=orders",
        "/items//orders",
    ],
)
async def test_outside_path_opens_no_tab(suffix: str) -> None:
    browser = ConnectedBrowser(PolicyGate(settings()))
    browser.connect(Hello(version=1, connected=True, origins=(ORIGIN,)))
    result = await browser.scrape(ORIGIN + suffix, ScrapeOptions(timeout_s=0.05))
    assert result.status == "blocked" and "path" in (result.error or "")
    assert browser._commands.empty()


@pytest.mark.slow
async def test_redirect_and_final_spa_path_checked_independently() -> None:
    browser = ConnectedBrowser(PolicyGate(settings()))
    session = browser.connect(Hello(version=1, connected=True, origins=(ORIGIN, OTHER)))
    task = asyncio.create_task(browser.scrape(URL, ScrapeOptions()))
    command = await browser.next_command(session)
    for path, expected in [
        (URL, True),
        (ORIGIN + "/items", True),
        (ORIGIN + "/orders", False),
        (OTHER + "/items", False),
    ]:
        await browser.event(
            session, Authorize(id=command["id"], request="nav", url=path, method="GET")
        )
        assert (await browser.next_command(session))["allow_filtered"] is expected
    await browser.event(
        session, Capture(id=command["id"], url=URL, final_url=ORIGIN + "/orders", snapshot={})
    )
    doc = await task
    assert doc.status == "blocked" and not doc.markdown


async def test_failed_read_counts_across_reconnect_and_daemon_restart() -> None:
    config = settings(automatic_reads_per_hour=1)
    hello = Hello(version=1, connected=True, origins=(ORIGIN,))
    browser = ConnectedBrowser(PolicyGate(config))
    session = browser.connect(hello)
    connected_at = browser._last_read
    task = asyncio.create_task(browser.scrape(URL, ScrapeOptions(), automatic=True))
    command = await browser.next_command(session)
    await browser.event(session, Failure(id=command["id"], reason="capture_failed"))
    assert not (await task).ok
    assert browser._last_read == connected_at
    await browser.close()

    restarted = ConnectedBrowser(PolicyGate(config))
    restarted.connect(hello)
    login = page(URL, text="").model_copy(
        update={
            "status": "login_wall",
            "http_status": 401,
            "block": BlockInfo(kind="login_required", evidence="401", suggestion="Sign in"),
            "meta": {"login_evidence": "http_401"},
        }
    )
    result = await after_login(
        restarted, URL, ScrapeOptions(timeout_s=4), login, asyncio.get_running_loop().time()
    )
    assert result.status == "login_wall" and "hourly" in " ".join(result.diagnostics.warnings)
    assert restarted._commands.empty()


def test_limits_are_separate_from_login_permission() -> None:
    (hearth_home() / "config.toml").write_text(
        '[[connected_read_limits]]\norigin="https://example-forum.com"\n', encoding="utf-8"
    )
    config = Settings()
    assert config.connected_read_limits[0].automatic_reads_per_hour == 30
    assert not config.connected_browser.login_fallback_origins


def test_rolling_hour_expires_per_origin_and_survives_reopening(tmp_path: Path) -> None:
    db = tmp_path / "counts.db"
    assert quota.reserve(db, ORIGIN, 1, lambda: 3599)
    assert quota.reserve(db, OTHER, 1, lambda: 3601)
    assert not quota.reserve(db, ORIGIN, 1, lambda: 7198.9)
    assert quota.reserve(db, ORIGIN, 1, lambda: 7199)
    assert not quota.reserve(db, OTHER, 1, lambda: 7199)


async def test_two_daemons_share_the_last_slot(tmp_path: Path) -> None:
    db = tmp_path / "counts.db"
    results = await asyncio.gather(
        *(asyncio.to_thread(quota.reserve, db, ORIGIN, 1) for _ in range(2))
    )
    assert sorted(results) == [False, True]


@needs_connected_browser
async def test_expired_connection_cannot_dispatch_while_native_poll_is_waiting() -> None:
    browser = ConnectedBrowser(PolicyGate(settings()))
    session = browser.connect(Hello(version=1, connected=True, origins=(ORIGIN,)))
    poll = asyncio.create_task(browser.next_command(session))
    await asyncio.sleep(0)
    browser._last_read -= 901
    try:
        result = await browser.scrape(URL, ScrapeOptions(timeout_s=0.05), automatic=True)
        assert "Open Hearth from Chrome's extensions menu" in (result.error or "")
        assert not poll.done()
    finally:
        await browser.close()
        await poll
