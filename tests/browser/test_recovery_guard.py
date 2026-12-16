"""Run the production reader against local navigation, deadline and network failures."""

import asyncio
import logging
import sys
from contextlib import AbstractAsyncContextManager
from functools import partial
from pathlib import Path

import pytest
from playwright.async_api import Page
from tests.support.auth_proxy import tls_fixture
from tests.support.platform import SLOW_MACHINE
from tests.support.probe_site import serve

from hearth.config import HostPolicy, Settings, SettleSettings, paths
from hearth.egress.errors import EgressUnavailable
from hearth.engine.browser.settle import SettleResult
from hearth.engine.challenge import reader as probe
from hearth.engine.challenge.browser import RecoveryBrowser, open_recovery_browser
from hearth.engine.snapshot.page import PageSnapshot
from hearth.models import ScrapeOptions
from hearth.policy.gate import PolicyGate

pytestmark = pytest.mark.browser


async def read(url, *, budget_s=40, delay_s=0, settings=None):
    settings = settings or Settings()
    result = await probe.read_with_artifact(
        url,
        budget_s=budget_s,
        delay_s=delay_s,
        settings=settings,
        gate=PolicyGate(settings),
        options=ScrapeOptions(),
    )
    return result.document


TARGET = "example-forum.com"
PASSAGE = "The observatory measured the depth of the snow at every station."
ARTICLE = f"<title>Field report</title><main><h1>Field report</h1><p>{PASSAGE}</p></main>"


# Both launches must enforce redirects and subresource policy at the network boundary.
both_launches = pytest.mark.parametrize(
    "isolated_browser", [False, True], ids=["identified", "experimental-flags"], indirect=True
)


@pytest.fixture(autouse=True)
def isolated_browser(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> None:
    async def resolve(host: str) -> tuple[str, ...]:
        if host not in {"fixture.test", TARGET}:
            logging.getLogger(__name__).warning("Rejected DNS for non-fixture host %s", host)
            raise OSError("Only this test's loopback hosts resolve")
        return ("127.0.0.1",)

    # The other cases exercise the same reader and teardown after launch.
    def identified_browser(
        proxy: dict[str, str], **_options: object
    ) -> AbstractAsyncContextManager[RecoveryBrowser]:
        return open_recovery_browser(proxy, conceal_automation=getattr(request, "param", False))

    monkeypatch.setattr(sys.modules[__name__], "PolicyGate", partial(PolicyGate, resolver=resolve))
    monkeypatch.setattr(probe, "open_recovery_browser", identified_browser)


async def test_delayed_article_and_explicit_budget(fixture_server: str) -> None:
    url = fixture_server + "/delayed"
    enough = await read(url, budget_s=20, delay_s=2)
    assert enough.ok, (enough.error, enough.meta)
    assert "Inserted after one second." in enough.markdown

    short = await read(url, budget_s=2, delay_s=5)
    assert short.status == "error" and not short.markdown
    assert "timeout" in (short.error or "").lower(), short.model_dump()


@pytest.mark.parametrize("delay_s", [0, 15])
async def test_rate_limit_stops_before_delayed_inspection(delay_s: float) -> None:
    with serve() as origin:
        origin.rate_limited.add("/limited")
        document = await read(origin.url("/limited"), budget_s=20, delay_s=delay_s)
        assert document.status == "error" and not document.markdown
        assert document.http_status == 429
        assert document.meta["retry_after"] == "120"
        assert document.meta["recovery_main_statuses"] == "[429]"
        assert document.meta["recovery_error_message_untrusted"] == "Observed HTTP 429"
        assert document.diagnostics.total_ms < 15_000
        assert len(origin.timestamps("/limited")) == 1


async def test_recovery_maintenance_sets_an_address_pause() -> None:
    with serve() as origin:
        origin.html["/limited"] = "<p>Under maintenance.</p>"
        origin.statuses["/limited"] = 503
        origin.headers["/limited"] = {"Retry-After": "3600"}
        url = origin.url("/limited")
        settings = Settings()
        gate = PolicyGate(settings)
        result = await probe.read_with_artifact(
            url, budget_s=20, settings=settings, gate=gate, options=ScrapeOptions()
        )
        assert result.document.http_status == 503
        deadline = asyncio.get_running_loop().time() + 30
        pause = gate.cooldown_past(url, deadline)
        assert pause and pause.address == url
        assert gate.cooldown_past(origin.url("/article"), deadline) is None
        assert len(origin.timestamps("/limited")) == 1


async def test_navigation_during_capture_rejects_old_dom(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    capture = probe.capture

    async def navigate_after_capture(page: Page, url: str, **kwargs) -> PageSnapshot:
        snapshot = await capture(page, url, **kwargs)
        await page.reload(wait_until="domcontentloaded")
        return snapshot

    monkeypatch.setattr(probe, "capture", navigate_after_capture)
    document = await read(fixture_server + "/delayed", budget_s=20, delay_s=2)
    assert document.status == "error" and not document.markdown
    assert document.error == "RuntimeError"
    assert document.meta["recovery_failure_phase"] == "capture_admission"
    assert (
        document.meta["recovery_error_message_untrusted"] == "Main response changed during capture"
    )


async def test_navigation_during_settle_recovers_current_document(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settle = probe.settle
    calls = 0
    with serve() as origin:
        origin.html["/challenge"] = ARTICLE
        origin.statuses["/challenge"] = 403
        origin.html["/article"] = ARTICLE

        async def navigate_while_settling(
            page: Page, settings: SettleSettings, *, deadline: float, **kwargs
        ) -> SettleResult:
            nonlocal calls
            calls += 1
            if calls == 1:
                # Use an actual navigation while an evaluation is pending, reproducing
                # the observed 403-to-200 context destruction without a third-party site.
                await page.evaluate(
                    "url => { setTimeout(() => location.replace(url), 10); "
                    "return new Promise(() => {}); }",
                    origin.url("/article"),
                )
            return await settle(page, settings, deadline=deadline)

        monkeypatch.setattr(probe, "settle", navigate_while_settling)
        document = await read(origin.url("/challenge"), budget_s=20, delay_s=0)
        assert document.ok and PASSAGE in document.markdown, (document.error, document.meta)
        assert document.meta["recovery_main_statuses"] == "[403, 200]"
        assert document.meta["recovery_settle_restarts"] == "1"
        assert document.final_url == origin.url("/article")
        assert calls == 2


async def test_settle_does_not_retry_other_script_errors(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = 0

    async def broken_script(
        page: Page, settings: SettleSettings, *, deadline: float, **kwargs
    ) -> SettleResult:
        nonlocal calls
        calls += 1
        await page.evaluate("() => { throw new Error('fixture evaluation failed'); }")
        raise AssertionError("The browser must report the JavaScript error")

    monkeypatch.setattr(probe, "settle", broken_script)
    document = await read(fixture_server + "/delayed", budget_s=20, delay_s=0)
    assert document.status == "error" and not document.markdown
    assert document.meta["recovery_failure_phase"] == "settle"
    assert "fixture evaluation failed" in document.meta["recovery_error_message_untrusted"]
    assert document.meta["recovery_settle_restarts"] == "0"
    assert calls == 1


@both_launches
async def test_cross_host_redirect_obeys_policy_and_paces_destination() -> None:
    with serve() as origin, serve() as target:
        origin.redirects["/start"] = target.url("/hop", host=TARGET)
        target.redirects["/hop"] = target.url("/article", host=TARGET)
        target.html["/article"] = ARTICLE
        url = origin.url("/start")
        denied = await read(
            url,
            budget_s=20,
            delay_s=0.5,
            settings=Settings(policy=(HostPolicy(host=TARGET, deny=True),)),
        )
        assert origin.timestamps("/start") and not denied.ok and not denied.markdown
        assert target.accepts == 0

        allowed = await read(
            url,
            budget_s=20,
            delay_s=0.5,
            settings=Settings(policy=(HostPolicy(host=TARGET, min_interval_s=1.0),)),
        )
        assert allowed.ok and PASSAGE in allowed.markdown, (allowed.error, allowed.meta)
        (first,) = target.timestamps("/hop")
        (last,) = target.timestamps("/article")
        logging.getLogger(__name__).info(
            "Destination redirect hops started %.3f s apart", last - first
        )
        assert last - first >= 0.95
        assert allowed.meta["recovery_main_statuses"] == "[302, 302, 200]"


@pytest.mark.parametrize("transport", ["worker", "wss"])
@both_launches
async def test_denied_transports_never_reach_listener(
    transport: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tls = None
    if transport == "wss":
        tls, _ = tls_fixture(tmp_path)
        install = probe.NetworkGuard.install

        async def trust_fixture_certificate(guard: probe.NetworkGuard) -> None:
            await install(guard)
            await guard.command("Security.setIgnoreCertificateErrors", {"ignore": True})

        monkeypatch.setattr(probe.NetworkGuard, "install", trust_fixture_certificate)
    with serve() as origin, serve(tls) as target:
        if transport == "worker":
            destination = target.url("/article", host=TARGET)
            target.html["/article"] = ARTICLE
            origin.javascript["/worker.js"] = (
                "fetch('/attempt').then(() => fetch("
                + repr(destination)
                + ", {mode: 'no-cors'})).then(() => postMessage('ok'));"
            )
            script = "new Worker('/worker.js').onmessage = () => fetch('/opened')"
        else:
            destination = target.url("/socket", host=TARGET).replace("https:", "wss:")
            script = (
                "fetch('/attempt').then(() => { const socket = new WebSocket("
                + repr(destination)
                + "); socket.onopen = () => fetch('/opened'); })"
            )
        origin.html["/start"] = ARTICLE + f"<script>{script}</script>"
        origin.html["/attempt"] = origin.html["/opened"] = "observed"
        url = origin.url("/start")
        denied = Settings(policy=(HostPolicy(host=TARGET, deny=True),))
        if transport == "wss":
            # CONNECT is rejected by the relay and invalidates this read's route.
            with pytest.raises(EgressUnavailable):
                await read(url, budget_s=20, delay_s=SLOW_MACHINE, settings=denied)
        else:
            await read(url, budget_s=20, delay_s=SLOW_MACHINE, settings=denied)
        assert origin.timestamps("/attempt"), "Page or worker never ran the request"
        assert target.accepts == 0 and not origin.timestamps("/opened")

        control = await read(url, budget_s=20, delay_s=SLOW_MACHINE)
        assert origin.timestamps("/opened"), (control.error, control.meta)
        assert target.timestamps("/article" if transport == "worker" else "/socket")
        assert control.ok and PASSAGE in control.markdown, (control.error, control.meta)


async def test_cancelled_read_releases_owned_profile(fixture_server):
    running = asyncio.create_task(read(fixture_server + "/delayed", budget_s=30, delay_s=20))
    await asyncio.sleep(2)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    assert not list(paths().chrome_profiles.glob("hearth-recovery-*"))
