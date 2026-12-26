import asyncio
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from hearth.config import Settings
from hearth.config.connected_browser import catalog, protected
from hearth.connected_browser import quota
from hearth.connected_browser.after_check import AfterCheck, _outcome
from hearth.connected_browser.protocol import Authorize, Capture, Hello, SiteAccess
from hearth.connected_browser.service import ConnectedBrowser
from hearth.connected_browser.status import ALLOW, details, render
from hearth.engine.ladder.signed_in import MET_CHECK
from hearth.models import BlockInfo, DocStats, Document, ScrapeOptions
from hearth.output.document import render_header
from hearth.policy.gate import PolicyGate
from tests.support.fake_engine import page
from tests.support.platform import needs_connected_browser

SITE = "https://service.example"
OTHER = "https://unrelated.example"
ARTICLE = json.loads(Path("tests/fixtures/own-article-cdp.json").read_text(encoding="utf-8"))


@pytest.fixture
def registry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(protected, "rules", lambda: (frozenset({"service.example"}), {"portal"}))


def test_protected_host_boundaries_and_precedence(registry: None) -> None:
    default = protected.AnySiteSettings()
    assert all(
        default.protected(host)
        for host in ("SERVICE.EXAMPLE.", "a.service.example", "portal.school.example")
    )
    assert not any(
        default.protected(host)
        for host in ("notservice.example", "service.example.net", "webportal.example")
    )
    overrides = protected.AnySiteSettings(
        allow_protected=("a.service.example",), also_protect=("team.a.service.example",)
    )
    assert not overrides.protected("a.service.example")
    assert overrides.protected("team.a.service.example") and overrides.protected(
        "b.a.service.example"
    )
    off = overrides.model_copy(update={"protect_builtin": False})
    assert not off.protected("service.example") and off.protected("sub.team.a.service.example")
    wire = overrides.resource_policy()
    assert "service.example" in wire["domains"] and "portal" in wire["labels"]
    assert wire["allow"] == ["a.service.example"]
    assert off.resource_policy()["labels"] == []
    conflict = protected.AnySiteSettings(
        also_protect=("private.example",), allow_protected=("files.private.example",)
    )
    assert conflict.resource_policy()["allow"] == []
    with pytest.raises(ValidationError):
        protected.AnySiteSettings(allow_protected=("*.example",))


def test_builtin_rules_cover_private_services_without_blocking_public_domains() -> None:
    mode = protected.AnySiteSettings()
    assert all(
        mode.protected(host)
        for host in (
            "docs.google.com",
            "drive.google.com",
            "photos.google.com",
            "calendar.google.com",
            "contacts.google.com",
            "keep.google.com",
            "www.dropbox.com",
            "team.app.box.com",
            "onedrive.live.com",
            "tenant-my.sharepoint.com",
            "www.notion.so",
            "claude.ai",
            "chatgpt.com",
            "gemini.google.com",
            "wd5.myworkday.com",
            "my.adp.com",
            "app.gusto.com",
            "app.rippling.com",
            "app.carta.com",
            "shareworks.solium.com",
            "us.etrade.com",
            "portal.discover.com",
            "www.sofi.com",
            "secure.ally.com",
            "wise.com",
            "app.mercury.com",
            "healthy.kaiserpermanente.org",
            "www.onemedical.com",
            # A www./app. entry covers its whole domain.
            "help.dropbox.com",
            "mercury.com",
            "www.box.com",  # app.box.com is listed, so box.com is covered
            "127.0.0.1",
            "intranet.local",
        )
    )
    assert not any(
        mode.protected(host)
        for host in (
            "www.google.com",
            "support.google.com",
            "www.notion.com",
            "www.workday.com",
            "www.adp.com",
            "www.discover.com",
            "www.ally.com",
            "percy.notion.site",
            "www.uscis.gov",
        )
    )


@needs_connected_browser
@pytest.mark.parametrize("any_site", [True, False])
async def test_the_window_is_told_which_site_waits_for_the_persons_yes(
    any_site: bool, registry: None
) -> None:
    settings = Settings(connected_any_site={"enabled": any_site})
    browser = ConnectedBrowser(PolicyGate(settings))
    browser.connect(Hello(version=1, connected=True, origins=("https://chosen.example",)))
    refused = await browser.scrape(OTHER + "/private/page?token=1", ScrapeOptions())
    assert refused.error == f"{OTHER} is not allowed. {ALLOW}"
    assert browser._commands.get_nowait() == {"type": "not_allowed", "origin": OTHER}
    # A read hearth starts by itself is no question to the person, and neither is a
    # protected site: no yes would open it.
    await browser.scrape(OTHER + "/page", ScrapeOptions(), automatic=True, after="check")
    if any_site:
        await browser.scrape(SITE + "/page", ScrapeOptions())
    assert browser._commands.empty()
    if any_site:
        said = render(details(settings, browser.status()))
        assert "the 1 site allowed in Hearth's window: https://chosen.example" in said
        assert "unconfirmed" not in said


@needs_connected_browser
async def test_a_refused_site_is_told_after_a_read_and_never_fills_the_queue(
    registry: None,
) -> None:
    browser = ConnectedBrowser(PolicyGate(Settings(connected_any_site={"enabled": True})))
    browser.connect(Hello(version=1, connected=True))
    browser._send({"type": "cancel", "id": "0" * 32})  # Every finished read leaves one behind.
    for _ in range(20):
        await browser.scrape(OTHER + "/page", ScrapeOptions())
    kinds = [browser._commands.get_nowait()["type"] for _ in range(browser._commands.qsize())]
    assert kinds[:2] == ["cancel", "not_allowed"]
    assert len(kinds) <= 4 and browser.status()["connected"]


@needs_connected_browser
async def test_chrome_hears_of_a_changed_setting_before_the_next_read(
    registry: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A poll that was waiting when the setting changed must not hand over the read first:
    the extension would refuse it as a site nobody allowed."""
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    browser = ConnectedBrowser(PolicyGate(Settings(connected_any_site={"enabled": False})))
    session = browser.connect(Hello(version=1, connected=True), resumable=True)
    await browser.event(session, SiteAccess(type="site_access", all_hosts=True))
    first = await browser.next_command(session)
    assert first["type"] == "session" and first["protected_rules"] is None
    waiting = asyncio.create_task(browser.next_command(session))
    await asyncio.sleep(0)
    browser.gate = PolicyGate(Settings(connected_any_site={"enabled": True}))
    read = asyncio.create_task(browser.scrape(OTHER + "/page", ScrapeOptions(timeout_s=2)))
    said = [(await waiting)["type"]]
    async with asyncio.timeout(2):
        while said[-1] != "read":
            said.append((await browser.next_command(session))["type"])
    read.cancel()
    assert "session" in said, said


@needs_connected_browser
@pytest.mark.parametrize(
    "fields", [{"allow_protected": ["service.example"]}, {"protect_builtin": False}]
)
async def test_protection_overrides_allow_one_read_but_never_override_machine_policy(
    fields: dict, registry: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    machine = tmp_path / "machine.toml"
    machine.write_text(
        '[[policy]]\nhost="example-forum.com"\nconnected_browser=false\n', encoding="utf-8"
    )
    monkeypatch.setenv("HEARTH_POLICY_FILE", str(machine))
    settings = Settings(connected_any_site={"enabled": True, **fields})
    assert settings.policy_hash == Settings().policy_hash
    browser = ConnectedBrowser(PolicyGate(settings))
    session = browser.connect(Hello(version=1, connected=True))
    url = SITE + "/page"
    old = await browser.scrape(url, ScrapeOptions())
    assert not old.ok and browser._commands.get_nowait()["type"] == "not_allowed"
    assert browser._commands.empty()
    await browser.event(session, SiteAccess(type="site_access", all_hosts=True))
    denied = await browser.scrape("https://example-forum.com/page", ScrapeOptions())
    assert not denied.ok and browser._commands.empty()
    task = asyncio.create_task(browser.scrape(url, ScrapeOptions(), automatic=True))
    command = await browser.next_command(session)
    assert command["any_site"]
    async with asyncio.timeout(2):
        for target, allowed in (
            (url, True),
            (SITE + "/elsewhere", False),
            (OTHER + "/page", False),
        ):
            await browser.event(
                session, Authorize(id=command["id"], request="nav", url=target, method="GET")
            )
            decision = await browser.next_command(session)
            assert decision["allow_filtered"] is allowed
            assert decision.get("allowed") is not True  # A legacy worker must stop at this step.
        await browser.event(
            session,
            Capture(
                id=command["id"],
                url=url,
                final_url=url,
                http_status=200,
                snapshot=ARTICLE,
            ),
        )
        assert (await task).ok
    status = render(details(settings, browser.status()))
    assert (
        "Connected, reading any site" in status
        and "30 per origin" in status
        and "60 total" in status
    )


async def test_protected_host_with_preexisting_exact_grant_is_refused(registry: None) -> None:
    browser = ConnectedBrowser(PolicyGate(Settings(connected_any_site={"enabled": True})))
    session = browser.connect(Hello(version=1, connected=True, origins=(SITE,)))
    for active in (False, True):
        await browser.event(session, SiteAccess(type="site_access", all_hosts=active))
        result = await browser.scrape(SITE, ScrapeOptions())
        assert result.status == "blocked" and "Protected host" in (result.error or "")
        assert browser._commands.empty()


async def test_two_origins_compete_for_one_global_slot(tmp_path: Path) -> None:
    db = tmp_path / "attempts.db"
    results = await asyncio.gather(
        *(
            asyncio.to_thread(quota.reserve_attempt, db, origin, 3, 1, lambda: 600)
            for origin in (SITE, OTHER)
        )
    )
    assert results.count(None) == results.count(quota.TOTAL_CEILING) == 1
    assert quota.reserve_attempt(db, SITE, 3, 1, lambda: 4200) is None


def test_any_site_opts_into_mcp_and_startup_but_respects_explicit_mcp_disable() -> None:
    assert not Settings().keepalive_for(False) and not Settings().connected_mcp
    mode = Settings(connected_any_site={"enabled": True})
    assert mode.keepalive_for(False) and mode.connected_mcp
    assert not Settings(
        connected_any_site={"enabled": True}, connected_browser={"allow_mcp": False}
    ).connected_mcp


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/dp/B000000003", "price"),
        ("/s?k=desk", "product cards"),
        ("/orders", "preserves useful content"),
    ],
)
async def test_unconfigured_catalog_applies_to_extraction_only(
    path: str, expected: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # No site is contacted. Feed the captured fixture article through the public catalog grammar.
    origin = "https://www.shop.example"
    monkeypatch.setattr(catalog, "_origins", lambda: {origin: "amazon"})
    url = origin + path
    browser = ConnectedBrowser(PolicyGate(Settings(connected_any_site={"enabled": True})))
    session = browser.connect(Hello(version=1, connected=True))
    await browser.event(session, SiteAccess(type="site_access", all_hosts=True))
    read = asyncio.create_task(browser.scrape(url, ScrapeOptions()))
    command = await browser.next_command(session)
    assert command["url"] == url
    await browser.event(
        session,
        Capture(id=command["id"], url=url, final_url=url, http_status=200, snapshot=ARTICLE),
    )
    result = await read
    assert result.ok and expected.lower() in result.markdown.lower()


@pytest.mark.parametrize(
    ("status", "code", "kind"),
    [
        ("blocked", 429, "rate_limited"),
        ("blocked", 429, "waf_generic"),
        ("blocked", 503, "rate_limited"),
        ("error", 500, "http_error"),
        ("error", None, "egress_unavailable"),
    ],
)
async def test_rate_limits_and_reader_errors_do_not_use_the_any_site_profile(
    status: str, code: int | None, kind: str
) -> None:
    # A site that asked to wait is not asked again through the user's browser.
    settings = Settings(
        connected_any_site={"enabled": True}, connected_check_fallback={"origins": [SITE]}
    )
    browser = ConnectedBrowser(PolicyGate(settings))
    session = browser.connect(Hello(version=1, connected=True, origins=(SITE,)))
    await browser.event(session, SiteAccess(type="site_access", all_hosts=True))
    document = page(SITE).model_copy(
        update={
            "status": status,
            "http_status": code,
            "block": BlockInfo(kind=kind, evidence="fixture", suggestion=""),
        }
    )
    outcome = await AfterCheck(browser)(
        SITE, ScrapeOptions(), document, asyncio.get_running_loop().time() + 5
    )
    assert outcome is None and browser._commands.empty()


@pytest.mark.parametrize(
    ("status", "code", "kind"),
    [
        ("blocked", 403, "http_403"),
        ("blocked", 200, "waf_generic"),
        ("blocked", 403, "cloudflare_challenge"),
        # A vendor's check served with status 429 is a check; a rate limit carries rate
        # headers and is classified before any check (detect.py).
        ("blocked", 429, "datadome"),
        ("blocked", 429, "perimeterx"),
        # A bare 503 with no rate headers: a shop sent it to this reader's listing page.
        ("error", 503, "http_error"),
        # Refusals a reply names the person's Chrome for (offer.py): it must then be asked.
        ("error", 418, "http_error"),
        ("blocked", 403, "akamai"),
        # A page that only refuses, served as if it were the page asked for.
        ("blocked", 200, "refusal_page"),
    ],
)
async def test_a_check_or_a_403_on_an_unlisted_site_is_read_once_through_the_profile(
    monkeypatch: pytest.MonkeyPatch, status: str, code: int, kind: str
) -> None:
    # The origin is in no list: any-site mode is the consent. One automatic read, marked.
    browser = ConnectedBrowser(PolicyGate(Settings(connected_any_site={"enabled": True})))
    session = browser.connect(Hello(version=1, connected=True))
    await browser.event(session, SiteAccess(type="site_access", all_hosts=True))
    calls: list[tuple[str, bool, str]] = []

    async def read(url: str, options: ScrapeOptions, *, automatic: bool, after: str) -> Document:
        calls.append((url, automatic, after))
        return page(url, text="Session-only sentence.").model_copy(
            update={"tier": "connected_browser"}
        )

    monkeypatch.setattr(browser, "scrape", read)
    public = page(SITE).model_copy(
        update={
            "status": status,
            "http_status": code,
            "block": BlockInfo(kind=kind, evidence="fixture", suggestion=""),
        }
    )
    outcome = await AfterCheck(browser)(
        SITE, ScrapeOptions(), public, asyncio.get_running_loop().time() + 20
    )
    assert calls == [(SITE, True, "check")]
    assert outcome is not None and outcome.document is not None
    assert "connected_check_fallback" in outcome.document.diagnostics.warnings
    assert (
        "Your settings let your own Chrome read this page when the public reader could not."
        in render_header(outcome.document)
    )


@pytest.mark.parametrize(("sentences", "replaced"), [(20, True), (0, False)])
async def test_an_almost_empty_page_is_replaced_only_by_a_longer_one(
    monkeypatch: pytest.MonkeyPatch, sentences: int, replaced: bool
) -> None:
    browser = ConnectedBrowser(PolicyGate(Settings(connected_any_site={"enabled": True})))
    session = browser.connect(Hello(version=1, connected=True))
    await browser.event(session, SiteAccess(type="site_access", all_hosts=True))

    async def read(url: str, options: ScrapeOptions, *, automatic: bool, after: str) -> Document:
        text = "The lamp is made of oak. " * sentences
        return page(url).model_copy(
            update={"tier": "connected_browser", "markdown": text or "Denied"}
        )

    monkeypatch.setattr(browser, "scrape", read)
    denied = "# Access Denied\n\nYou don't have permission to access this page."
    public = page(SITE).model_copy(
        update={"title": "Access Denied", "markdown": denied, "stats": DocStats(words=12)}
    )
    outcome = await AfterCheck(browser)(
        SITE, ScrapeOptions(), public, asyncio.get_running_loop().time() + 20
    )
    assert (outcome is not None and outcome.document is not None) is replaced


@pytest.mark.parametrize(("kind", "asks"), [("waf_generic", True), ("http_403", False)])
def test_the_profile_meeting_the_same_block_asks_for_a_pass_only_when_one_exists(
    kind: str, asks: bool
) -> None:
    met = page(SITE).model_copy(
        update={"status": "blocked", "block": BlockInfo(kind=kind, evidence="x", suggestion="")}
    )
    outcome = _outcome(met)
    assert outcome.document is None and outcome.warning == MET_CHECK
    assert ("pass it" in outcome.step) is asks


async def test_a_check_on_a_protected_site_stays_with_the_public_reader() -> None:
    settings = Settings(connected_any_site={"enabled": True, "also_protect": ["service.example"]})
    browser = ConnectedBrowser(PolicyGate(settings))
    session = browser.connect(Hello(version=1, connected=True))
    await browser.event(session, SiteAccess(type="site_access", all_hosts=True))
    public = page(SITE).model_copy(
        update={
            "status": "blocked",
            "http_status": 403,
            "block": BlockInfo(kind="cloudflare_challenge", evidence="fixture", suggestion=""),
        }
    )
    outcome = await AfterCheck(browser)(
        SITE, ScrapeOptions(), public, asyncio.get_running_loop().time() + 20
    )
    assert outcome is None and browser._commands.empty()


async def test_the_automatic_read_after_a_check_stays_on_its_origin() -> None:
    # service.py: a redirect inside the origin is the same page; another origin is not.
    browser = ConnectedBrowser(PolicyGate(Settings(connected_any_site={"enabled": True})))
    session = browser.connect(Hello(version=1, connected=True))
    await browser.event(session, SiteAccess(type="site_access", all_hosts=True))
    read = asyncio.create_task(
        browser.scrape(SITE + "/item", ScrapeOptions(), automatic=True, after="check")
    )
    command = await browser.next_command(session)
    assert command["url"] == SITE + "/item"
    await browser.event(
        session,
        Capture(
            id=command["id"],
            url=SITE + "/item",
            final_url="https://elsewhere.example/item",
            http_status=200,
            snapshot=ARTICLE,
        ),
    )
    result = await read
    assert not result.ok and "outside the site grant" in (result.error or "")


async def test_publisher_cutoff_retries_once_and_preserves_preview_label(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = SITE + "/story"
    public = page(url, text="First paragraph.\n\nThis story continues for subscribers.").model_copy(
        update={"http_status": 200}
    )
    browser = ConnectedBrowser(PolicyGate(Settings(connected_any_site={"enabled": True})))
    reads = []

    async def read(target: str, options: ScrapeOptions, *, automatic: bool) -> Document:
        reads.append((target, automatic))
        diagnostics = public.diagnostics.model_copy(update={"warnings": ("possible_paywall",)})
        return public.model_copy(update={"tier": "connected_browser", "diagnostics": diagnostics})

    monkeypatch.setattr(browser, "scrape", read)
    after = await AfterCheck(browser)(
        url, ScrapeOptions(), public, asyncio.get_running_loop().time() + 5
    )
    assert reads == [(url, True)]
    assert (
        after
        and after.document
        and "connected_subscription_preview" in after.document.diagnostics.warnings
    )
    header = render_header(after.document)
    assert "The signed-in browser also sees only the preview" in header
    assert "Paywall likely" not in header


async def test_an_access_limited_public_abstract_is_returned_without_an_account_read() -> None:
    public = page(SITE, text="An abstract.").model_copy(update={"http_status": 200})
    diagnostics = public.diagnostics.model_copy(
        update={"warnings": ("possible_paywall", "abstract_access_required")}
    )
    public = public.model_copy(update={"diagnostics": diagnostics})
    browser = ConnectedBrowser(PolicyGate(Settings(connected_any_site={"enabled": True})))
    outcome = await AfterCheck(browser)(
        SITE, ScrapeOptions(), public, asyncio.get_running_loop().time() + 5
    )
    assert outcome is None and browser._commands.empty()
