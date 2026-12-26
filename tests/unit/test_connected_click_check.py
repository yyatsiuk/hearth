"""A Cloudflare checkbox is clicked in the person's own Chrome, automatically.

The daemon detects the check; the extension is the hand. With `[connected_browser]
click_checks` on (the default) the read message carries `click_check` and the review carries
`click`, and a check that clears after the click reads the page it leads to. An automatic
read clicks too: no person, no popup, no handoff. Turning the setting off sends no click
(docs/DESIGN.md section 5, Explicit connected browser).
"""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from hearth.config import HostPolicy, Settings, hearth_home
from hearth.connected_browser import clicks, service
from hearth.connected_browser.protocol import (
    Capture,
    CaptureCandidate,
    CaptureReady,
    CheckClicked,
    Failure,
    Hello,
    SiteAccess,
)
from hearth.connected_browser.service import ConnectedBrowser
from hearth.models import Document, ScrapeOptions
from hearth.policy.gate import PolicyGate

SITE = "https://example-forum.com/series/1"
ARTICLE = json.loads(Path("tests/fixtures/own-article-cdp.json").read_text(encoding="utf-8"))
# The bounds, shortened so the real clock stays small.
BOUND_S = 0.3


class Extension:
    """The extension's side of one read."""

    def __init__(self, browser: ConnectedBrowser, session: str) -> None:
        self.browser, self.session = browser, session
        self.id = ""

    async def command(self, within: float = 2.0) -> dict[str, Any]:
        async with asyncio.timeout(within):
            return await self.browser.next_command(self.session)

    async def opened(self, *, click: bool) -> None:
        read = await self.command()
        assert read["type"] == "read" and read["url"] == SITE
        assert read.get("click_check", False) is click
        assert read.get("click_report", False) is click
        self.id = str(read["id"])

    async def clicked(self) -> None:
        await self.browser.event(self.session, CheckClicked(type="check_clicked", id=self.id))

    async def shows(self, check: bool) -> dict[str, Any]:
        capture = Capture(
            id=self.id,
            url=SITE,
            final_url=SITE,
            http_status=403 if check else 200,
            headers={"cf-mitigated": "challenge"} if check else {},
            snapshot=ARTICLE,
        )
        candidate = CaptureCandidate(type="capture_candidate", capture=capture)
        await self.browser.event(self.session, candidate)
        review = await self.command()
        assert review["type"] == "capture_review" and review["id"] == self.id
        return review


async def _start(
    monkeypatch: pytest.MonkeyPatch, *, click: bool, automatic: bool = False
) -> tuple[Extension, asyncio.Task[Document]]:
    monkeypatch.setattr(service, "CHECK_CLEARS_S", BOUND_S)
    monkeypatch.setattr(service, "CLICK_CLEARS_S", BOUND_S)
    settings = Settings(
        connected_any_site={"enabled": True},
        connected_browser={"click_checks": click},
        policy=(HostPolicy(host="example-forum.com"),),
    )
    browser = ConnectedBrowser(PolicyGate(settings))
    session = browser.connect(Hello(version=1, connected=True))
    await browser.event(session, SiteAccess(type="site_access", all_hosts=True))
    read = asyncio.create_task(
        browser.scrape(
            SITE,
            ScrapeOptions(timeout_s=20),
            automatic=automatic,
            after="check" if automatic else "login",
        )
    )
    extension = Extension(browser, session)
    await extension.opened(click=click)
    return extension, read


async def test_a_clicked_check_reads_the_page_it_leads_to(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    extension, read = await _start(monkeypatch, click=True)
    review = await extension.shows(check=True)
    assert review["wait"] and review["click"]
    # The click cleared the check and the site reloaded past it.
    assert not (await extension.shows(check=False))["wait"]
    with pytest.raises(TimeoutError):
        await extension.command(within=BOUND_S * 2)  # the click bound no longer applies
    await extension.browser.event(
        extension.session, CaptureReady(type="capture_ready", id=extension.id)
    )
    document = await asyncio.wait_for(read, 2)
    assert document.ok and document.tier == "connected_browser"


async def test_an_automatic_read_clicks_without_a_person(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    extension, read = await _start(monkeypatch, click=True, automatic=True)
    review = await extension.shows(check=True)
    assert review["wait"] and review["click"]
    assert "offer_after_ms" not in review  # no handoff is offered
    assert not (await extension.shows(check=False))["wait"]
    await extension.browser.event(
        extension.session, CaptureReady(type="capture_ready", id=extension.id)
    )
    document = await asyncio.wait_for(read, 2)
    assert document.ok and document.tier == "connected_browser"


async def test_clicking_can_be_turned_off(monkeypatch: pytest.MonkeyPatch) -> None:
    extension, read = await _start(monkeypatch, click=False)
    review = await extension.shows(check=True)
    assert review["wait"] and "click" not in review
    assert (await extension.command(within=BOUND_S + 1.0))["type"] == "cancel"
    await extension.browser.event(extension.session, Failure(id=extension.id, reason="cancelled"))
    assert (await read).status == "blocked"


async def test_a_clicked_check_that_never_clears_ends_blocked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    extension, read = await _start(monkeypatch, click=True)
    review = await extension.shows(check=True)
    assert review["click"]
    # The tab holds the check open after the click; the daemon gives up at the click bound.
    cancel = await extension.command(within=BOUND_S + 1.0)
    assert cancel == {"type": "cancel", "id": extension.id}
    await extension.browser.event(extension.session, Failure(id=extension.id, reason="cancelled"))
    document = await asyncio.wait_for(read, 2)
    assert document.status == "blocked" and document.block is not None
    assert document.block.kind == "cloudflare_challenge"


def _counted() -> clicks.Clicks:
    return clicks.counted(hearth_home() / clicks.FILE)


async def test_a_click_is_counted_with_the_site_and_whether_the_page_opened(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    extension, read = await _start(monkeypatch, click=True)
    await extension.shows(check=True)
    await extension.clicked()
    await extension.shows(check=False)
    await extension.browser.event(
        extension.session, CaptureReady(type="capture_ready", id=extension.id)
    )
    assert (await asyncio.wait_for(read, 2)).ok
    counted = _counted()
    assert (counted.total, counted.opened) == (1, 1)
    assert counted.last is not None and counted.last.site == "example-forum.com"


async def test_a_click_that_did_not_open_the_page_is_counted_as_such(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    extension, read = await _start(monkeypatch, click=True)
    await extension.shows(check=True)
    await extension.clicked()
    await extension.command(within=BOUND_S + 1.0)
    await extension.browser.event(extension.session, Failure(id=extension.id, reason="cancelled"))
    assert (await asyncio.wait_for(read, 2)).status == "blocked"
    assert (_counted().total, _counted().opened) == (1, 0)


async def test_a_check_without_a_checkbox_counts_no_click(monkeypatch: pytest.MonkeyPatch) -> None:
    extension, read = await _start(monkeypatch, click=True)
    assert (await extension.shows(check=True))["click"]  # Asked for, but there was none to click.
    await extension.command(within=BOUND_S + 1.0)
    await extension.browser.event(extension.session, Failure(id=extension.id, reason="cancelled"))
    await asyncio.wait_for(read, 2)
    assert not (hearth_home() / clicks.FILE).exists()


async def test_a_count_that_cannot_be_written_does_not_fail_the_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (hearth_home() / clicks.FILE).mkdir(parents=True)
    extension, read = await _start(monkeypatch, click=True)
    await extension.shows(check=True)
    await extension.clicked()
    await extension.shows(check=False)
    await extension.browser.event(
        extension.session, CaptureReady(type="capture_ready", id=extension.id)
    )
    assert (await asyncio.wait_for(read, 2)).ok


def test_clicks_older_than_the_kept_time_are_dropped(tmp_path: Path) -> None:
    path = tmp_path / clicks.FILE
    clicks.record(path, "old.example.com", opened=True, clock=lambda: 1_000.0)
    later = 1_000.0 + clicks.KEPT_S + 1
    assert clicks.counted(path, clock=lambda: later).total == 0
    clicks.record(path, "new.example.com", opened=False, clock=lambda: later)
    # Seen from the first click's time, only what is still in the file can count.
    assert clicks.counted(path, clock=lambda: 1_000.0).total == 1


def test_the_status_says_how_often_it_clicked(tmp_path: Path) -> None:
    path = tmp_path / clicks.FILE
    assert clicks.line(path, enabled=False) == ""
    assert clicks.line(path, enabled=True) == (
        "Cloudflare checkboxes clicked in the last 90 days: none."
    )
    clicks.record(path, "one.example.com", opened=True)
    clicks.record(path, "two.example.com", opened=False)
    said = clicks.line(path, enabled=True)
    assert said.startswith("Cloudflare checkboxes clicked in the last 90 days: 2.")
    assert "The page opened after 1." in said and "two.example.com" in said
