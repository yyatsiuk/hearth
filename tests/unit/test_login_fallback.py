import asyncio
from pathlib import Path

import pytest
from pydantic import ValidationError

from hearth.config import ConnectedBrowserSettings, HostPolicy, PolicySettings, Settings
from hearth.connected_browser.fallback import after_login
from hearth.connected_browser.protocol import Authorize, Failure, Hello
from hearth.connected_browser.service import ConnectedBrowser
from hearth.engine.document.assemble import from_snapshot
from hearth.engine.snapshot.page import Node, PageSnapshot
from hearth.models import BlockInfo, Document, ScrapeOptions
from hearth.policy.gate import PolicyGate
from tests.support.fake_engine import FakeEngine, page
from tests.unit.test_batch_output_files import service_client

ORIGIN = "https://example-forum.com"
OTHER = "https://other.example-forum.com"
URL = ORIGIN + "/article"


@pytest.mark.parametrize("value", [ORIGIN + "/team", "*.example-forum.com", ORIGIN + "?x=1"])
def test_login_fallback_refuses_to_widen_a_configured_origin(value: str) -> None:
    with pytest.raises(ValidationError):
        ConnectedBrowserSettings(login_fallback_origins=(value,))


async def test_automatic_read_refuses_even_another_granted_origin() -> None:
    settings = Settings(
        connected_browser=ConnectedBrowserSettings(login_fallback_origins=(ORIGIN, OTHER))
    )
    browser = ConnectedBrowser(PolicyGate(settings))
    session = browser.connect(Hello(version=1, connected=True, origins=(ORIGIN, OTHER)))
    task = asyncio.create_task(browser.scrape(URL, ScrapeOptions(), automatic=True))
    command = await browser.next_command(session)
    for url, expected in ((URL, True), (OTHER + "/redirected", False)):
        await browser.event(
            session,
            Authorize(id=command["id"], type="authorize", request="a", url=url, method="GET"),
        )
        assert (await browser.next_command(session))["allow_filtered"] is expected
    await browser.event(session, Failure(id=command["id"], reason="policy_denied"))
    assert not (await task).ok


async def test_retry_policy_refuses_automatic_read_before_opening_tab() -> None:
    settings = Settings(
        connected_browser=ConnectedBrowserSettings(login_fallback_origins=(ORIGIN,)),
        policy=(HostPolicy(host="example-forum.com", retry_on_block=False),),
    )
    browser = ConnectedBrowser(PolicyGate(settings))
    browser.connect(Hello(version=1, connected=True, origins=(ORIGIN,)))
    result = await browser.scrape(URL, ScrapeOptions(), automatic=True)
    assert result.status == "blocked" and not browser.status()["busy"]


async def test_short_remaining_budget_does_not_start_another_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    browser = ConnectedBrowser(
        PolicyGate(
            Settings(connected_browser=ConnectedBrowserSettings(login_fallback_origins=(ORIGIN,)))
        )
    )
    public = page(URL).model_copy(
        update={
            "status": "login_wall",
            "http_status": 401,
            "block": BlockInfo(kind="login_required", evidence="401", suggestion="sign in"),
            "meta": {"login_evidence": "http_401"},
        }
    )

    async def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("The caller's deadline has passed")

    monkeypatch.setattr(browser, "scrape", forbidden)
    result = await after_login(
        browser, URL, ScrapeOptions(timeout_s=1), public, asyncio.get_running_loop().time() - 0.5
    )
    assert result.status == public.status
    assert "connected_login_fallback_unavailable" in result.diagnostics.warnings


@pytest.mark.parametrize(
    ("source", "choice", "mcp_enabled"), [("cli", "public", True), ("mcp", "auto", False)]
)
async def test_public_override_and_mcp_switch_keep_a_granted_login_public(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, source: str, choice: str, mcp_enabled: bool
) -> None:
    settings = Settings(
        connected_browser=ConnectedBrowserSettings(
            allow_mcp=mcp_enabled, login_fallback_origins=(ORIGIN,)
        ),
        policy_defaults=PolicySettings(allow_private_hosts=True),
    )
    login = page(URL).model_copy(
        update={
            "status": "login_wall",
            "http_status": 401,
            "block": BlockInfo(kind="login_required", evidence="401", suggestion="sign in"),
            "meta": {"login_evidence": "http_401"},
            "markdown": "",
        }
    )

    async def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("An explicit public read or disabled MCP must never dispatch")

    monkeypatch.setattr(ConnectedBrowser, "scrape", forbidden)
    async with service_client(monkeypatch, tmp_path, FakeEngine({URL: login}), settings) as client:
        response = await client.post(
            "/v1/scrape",
            json={"url": URL, "cwd": str(tmp_path), "source": source, "browser": choice},
        )
        assert response.status_code == 200 and response.json()["status"] == "login_wall"


@pytest.mark.parametrize(
    ("status", "headers", "password", "expected"),
    [
        (401, {}, False, "http_401"),
        (200, {}, True, "password_form"),
        (200, {}, False, None),
        (401, {"Retry-After": "0"}, False, None),
        (200, {"X-RateLimit-Remaining": "0"}, True, None),
        (401, {"WWW-Authenticate": "Basic"}, False, None),
        (999, {}, True, None),
        (401, {"Cf-Mitigated": "challenge"}, True, None),
    ],
)
def test_rendered_login_evidence(
    status: int, headers: dict[str, str], password: bool, expected: str | None
) -> None:
    root = Node(
        tag="main",
        children=(Node(tag="input", attrs={"type": "password" if password else "text"}),),
    )
    snap = PageSnapshot(URL, URL, root, http_status=status, headers=headers, title="Sign in")
    assert from_snapshot(snap, ScrapeOptions()).meta.get("login_evidence") == expected


@pytest.mark.parametrize("outcome", ["error", "crash", "rate_limit", "wrong_origin"])
async def test_failed_or_ineligible_retry_preserves_public_result(
    monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    browser = ConnectedBrowser(
        PolicyGate(
            Settings(connected_browser=ConnectedBrowserSettings(login_fallback_origins=(ORIGIN,)))
        )
    )
    login = page(URL, text="").model_copy(
        update={
            "status": "login_wall",
            "http_status": 401,
            "block": BlockInfo(kind="login_required", evidence="401", suggestion="sign in"),
            "meta": {"login_evidence": "http_401"},
            "final_url": OTHER if outcome == "wrong_origin" else URL,
        }
    )
    calls = []

    async def attempt(url: str, options: ScrapeOptions, *, automatic: bool) -> Document:
        calls.append(url)
        assert automatic
        if outcome == "crash":
            raise OSError("local fixture")
        if outcome == "rate_limit":
            return page(url, text="").model_copy(
                update={
                    "status": "blocked",
                    "http_status": 429,
                    "block": BlockInfo(kind="rate_limited", evidence="429", suggestion="wait"),
                }
            )
        return page(url, text="").model_copy(update={"status": "error"})

    monkeypatch.setattr(browser, "scrape", attempt)
    result = await after_login(
        browser, URL, ScrapeOptions(), login, asyncio.get_running_loop().time()
    )
    assert calls == ([] if outcome == "wrong_origin" else [URL])
    assert result.status == ("blocked" if outcome == "rate_limit" else "login_wall")
    assert not result.markdown
    if outcome in {"error", "crash"}:
        assert "connected_login_fallback_unavailable" in result.diagnostics.warnings
