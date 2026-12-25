"""Only an explicit connected read with the owner's opt-in waits for a person.

The read through the user's browser after a public refusal watched a check page until its
read's time ran out, since nothing presses a check: a Broadway Direct page took 26.7 s to its
refusal on the installed build (2026-11-26). A page that is a check is now watched only as
long as checks have been seen to clear; any other page keeps its full time.

The fake extension below answers only the commands a real one gets, in order, and holds a
check page open: it never navigates unless the test says the check cleared.
"""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from hearth.config import HostPolicy, Settings
from hearth.connected_browser import service
from hearth.connected_browser.protocol import (
    Capture,
    CaptureCandidate,
    CaptureReady,
    Failure,
    Hello,
    SiteAccess,
)
from hearth.connected_browser.service import ConnectedBrowser
from hearth.models import Document, ScrapeOptions
from hearth.policy.gate import PolicyGate

SITE = "https://example-forum.com/series/1"
ARTICLE = json.loads(Path("tests/fixtures/own-article-cdp.json").read_text(encoding="utf-8"))
# The bound, shortened so the real clock stays small.
BOUND_S = 0.3


class Extension:
    """The extension's side of one read."""

    def __init__(self, browser: ConnectedBrowser, session: str) -> None:
        self.browser, self.session = browser, session
        self.id = ""

    async def command(self, within: float = 2.0) -> dict[str, Any]:
        async with asyncio.timeout(within):
            return await self.browser.next_command(self.session)

    async def opened(self, *, automatic: bool = True) -> None:
        read = await self.command()
        assert read["type"] == "read" and read["url"] == SITE and read["any_site"] is True
        assert read.get("owner_check", False) is (not automatic)
        self.id = str(read["id"])

    async def shows(self, check: bool, *, opted_in: bool = False) -> dict[str, Any]:
        capture = Capture(
            id=self.id,
            url=SITE,
            final_url=SITE,
            http_status=403 if check else 200,
            headers={"cf-mitigated": "challenge"} if check else {},
            snapshot=ARTICLE,
        )
        candidate = CaptureCandidate(
            type="capture_candidate", capture=capture, owner_check=opted_in
        )
        await self.browser.event(self.session, candidate)
        review = await self.command()
        assert review["type"] == "capture_review" and review["id"] == self.id
        return review


async def _start(
    monkeypatch: pytest.MonkeyPatch, *, automatic: bool = True, retry: bool = True
) -> tuple[Extension, asyncio.Task[Document]]:
    monkeypatch.setattr(service, "CHECK_CLEARS_S", BOUND_S)
    monkeypatch.setattr(service, "CLICK_CLEARS_S", BOUND_S)
    settings = Settings(
        connected_any_site={"enabled": True},
        policy=(HostPolicy(host="example-forum.com", retry_on_block=retry),),
    )
    browser = ConnectedBrowser(PolicyGate(settings))
    session = browser.connect(Hello(version=1, connected=True))
    await browser.event(session, SiteAccess(type="site_access", all_hosts=True))
    read = asyncio.create_task(
        browser.scrape(SITE, ScrapeOptions(timeout_s=20), automatic=automatic, after="check")
    )
    extension = Extension(browser, session)
    await extension.opened(automatic=automatic)
    return extension, read


@pytest.mark.parametrize("still_blocked", [True, False])
async def test_owner_gets_one_chance_and_only_a_new_read_can_succeed(
    monkeypatch: pytest.MonkeyPatch, still_blocked: bool
) -> None:
    extension, read = await _start(monkeypatch, automatic=False)
    review = await extension.shows(check=True, opted_in=True)
    assert review["wait"] and review["offer_after_ms"] == 300
    with pytest.raises(TimeoutError):
        await extension.command(within=BOUND_S * 2)
    # After the owner opens a tab, the extension consumes the offer on navigation.
    final = await extension.shows(check=still_blocked)
    assert not final["wait"] and "offer_after_ms" not in final
    await extension.browser.event(
        extension.session, CaptureReady(type="capture_ready", id=extension.id)
    )
    document = await asyncio.wait_for(read, 2)
    assert document.status == ("blocked" if still_blocked else "ok")


async def test_site_reloading_its_check_before_the_offer_does_not_restart_the_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    extension, read = await _start(monkeypatch, automatic=False)
    first = await extension.shows(check=True, opted_in=True)
    await asyncio.sleep(BOUND_S / 3)
    again = await extension.shows(check=True, opted_in=True)
    assert again["wait"] and 0 <= again["offer_after_ms"] < first["offer_after_ms"]
    assert not (await extension.shows(check=False))["wait"]
    await extension.browser.event(
        extension.session, CaptureReady(type="capture_ready", id=extension.id)
    )
    assert (await read).ok


@pytest.mark.parametrize("automatic", [True, False])
async def test_both_explicit_read_and_profile_opt_in_are_required(
    monkeypatch: pytest.MonkeyPatch, automatic: bool
) -> None:
    extension, read = await _start(monkeypatch, automatic=automatic)
    review = await extension.shows(check=True, opted_in=automatic)
    assert review["wait"] and "offer_after_ms" not in review
    assert (await extension.command())["type"] == "cancel"
    await extension.browser.event(extension.session, Failure(id=extension.id, reason="cancelled"))
    assert (await read).status == "blocked"


async def test_policy_can_allow_one_explicit_read_but_refuse_a_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    extension, read = await _start(monkeypatch, automatic=False, retry=False)
    review = await extension.shows(check=True, opted_in=True)
    assert "offer_after_ms" not in review
    assert (await extension.command())["type"] == "cancel"
    await extension.browser.event(extension.session, Failure(id=extension.id, reason="cancelled"))
    assert (await read).status == "blocked"


async def test_a_check_is_watched_only_as_long_as_checks_clear(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    extension, read = await _start(monkeypatch)
    loop = asyncio.get_running_loop()
    await extension.shows(check=True)
    shown = loop.time()
    # The tab holds the check open; the daemon gives up on it after the bound, not after 20 s.
    cancel = await extension.command(within=BOUND_S + 1.0)
    assert cancel == {"type": "cancel", "id": extension.id}
    assert BOUND_S - 0.05 <= loop.time() - shown < BOUND_S + 0.5
    # The extension closes its tab and says so; the reply is the check it showed.
    await extension.browser.event(extension.session, Failure(id=extension.id, reason="cancelled"))
    document = await asyncio.wait_for(read, 2)
    assert document.status == "blocked" and document.block is not None
    assert document.block.kind == "cloudflare_challenge"


@pytest.mark.slow
async def test_a_page_that_is_not_a_check_keeps_its_full_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    extension, read = await _start(monkeypatch)
    assert not (await extension.shows(check=False))["wait"]
    with pytest.raises(TimeoutError):
        await extension.command(within=BOUND_S * 3)  # nothing is cancelled
    await extension.browser.event(
        extension.session, CaptureReady(type="capture_ready", id=extension.id)
    )
    document = await asyncio.wait_for(read, 2)
    assert document.ok and document.tier == "connected_browser"


@pytest.mark.slow
async def test_a_check_that_clears_reads_the_page_it_leads_to(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    extension, read = await _start(monkeypatch)
    await extension.shows(check=True)
    await asyncio.sleep(BOUND_S / 3)
    await extension.shows(check=False)  # the site reloaded past its check
    with pytest.raises(TimeoutError):
        await extension.command(within=BOUND_S * 2)  # the bound no longer applies
    await extension.browser.event(
        extension.session, CaptureReady(type="capture_ready", id=extension.id)
    )
    document = await asyncio.wait_for(read, 2)
    assert document.ok
