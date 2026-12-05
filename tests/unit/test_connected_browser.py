import asyncio
import json
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from threading import Event as ThreadEvent
from typing import Any

import pytest
from pydantic import ValidationError

from hearth.config import HostPolicy, Settings
from hearth.config.daemon_paths import paths
from hearth.connected_browser.install import stage_path
from hearth.connected_browser.lease import Ended
from hearth.connected_browser.protocol import (
    Authorize,
    BuildReport,
    Capture,
    Failure,
    Hello,
    Profile,
)
from hearth.connected_browser.reader import document_from_capture
from hearth.connected_browser.service import ConnectedBrowser
from hearth.engine.direct.client import RawResource
from hearth.engine.http_first.extract import layout_free_snapshot
from hearth.models import ScrapeOptions
from hearth.origin import normalize_connected_url
from hearth.output.render import render_document
from hearth.policy.gate import PolicyGate
from hearth.ports import Admission
from hearth.reading.timing import ReadTiming, timing_scope
from tests.support.shop_page import FORM, PROMPT, URL


def test_connected_navigation_keeps_spa_route_and_query() -> None:
    url = "https://example-forum.com/app?utm_source=meaningful&view=issues#/issue/42"
    assert normalize_connected_url(url) == url
    with pytest.raises(ValueError):
        normalize_connected_url("https://faß.example/")
    hello = Hello(
        version=1, connected=True, origins=("https://example-forum.com", "https://faß.example")
    )
    assert hello.origins == ("https://example-forum.com",)


async def test_explicit_connected_read_obeys_veto_without_public_dns() -> None:
    async def no_dns(host: str) -> tuple[str, ...]:
        raise AssertionError("The connected browser owns DNS, including corporate VPN DNS")

    gate = PolicyGate(
        Settings(
            policy=(HostPolicy(host="example-forum.com", retry_on_block=False, fallback=False),)
        ),
        resolver=no_dns,
    )
    assert (await gate.allows_connected("https://example-forum.com/a")).allowed
    denied = PolicyGate(
        Settings(policy=(HostPolicy(host="example-forum.com", connected_browser=False),))
    )
    assert not (await denied.allows_connected("https://example-forum.com/a")).allowed


async def test_connected_read_requires_grant_and_closes_on_revocation() -> None:
    browser = ConnectedBrowser(PolicyGate(Settings()))
    before = await browser.scrape("https://example-forum.com/a", ScrapeOptions())
    assert before.status == "error" and "Connect" in (before.error or "")
    session = browser.connect(
        Hello(version=1, connected=True, origins=("https://example-forum.com",))
    )
    denied = await browser.scrape("https://ungranted.example/a", ScrapeOptions())
    assert denied.status == "blocked"
    task = asyncio.create_task(browser.scrape("https://example-forum.com/a", ScrapeOptions()))
    command = await browser.next_command(session)
    assert command["type"] == "read"
    busy = await browser.scrape("https://example-forum.com/b", ScrapeOptions())
    assert busy.status == "error" and "busy" in (busy.error or "").lower()
    await browser.event(session, Hello(version=1, connected=True, origins=()))
    result = await task
    assert result.status == "blocked" and not result.markdown
    assert (await browser.next_command(session))["type"] == "cancel"
    await browser.close()


@pytest.mark.parametrize(
    ("left", "pause", "expected"),
    [(1.0, False, [500]), (0.0, False, []), (120.0, False, [30_000]), (1.5, True, [])],
)
async def test_native_capture_leaves_time_to_close_inside_single_deadline(
    monkeypatch: pytest.MonkeyPatch, left: float, pause: bool, expected: list[int]
) -> None:
    loop = asyncio.get_running_loop()
    now = loop.time()
    monkeypatch.setattr(loop, "time", lambda: now)
    browser = ConnectedBrowser(PolicyGate(Settings()))
    origin = "https://example-forum.com"
    if pause:
        browser.gate.record_cooldown(origin + "/article", "1", http_status=429)
    session = browser.connect(Hello(version=1, connected=True, origins=(origin,)))
    deadlines: list[int] = []

    async def native() -> None:
        command = await browser.next_command(session)
        deadlines.append(command["timeout_ms"])
        await browser.event(session, Failure(id=command["id"], reason="timeout"))

    peer = asyncio.create_task(native())
    token = timing_scope.set(ReadTiming(call_deadline=now + left))
    try:
        result = await browser.scrape(origin + "/article", ScrapeOptions())
        assert result.tier == "connected_browser"
        if pause:
            assert result.block and result.block.kind == "rate_limited"
        else:
            assert result.error == "Connected browser: timeout"
        assert deadlines == expected
    finally:
        timing_scope.reset(token)
        peer.cancel()
        await asyncio.gather(peer, return_exceptions=True)
        await browser.close()


def test_capture_reuses_shared_extraction_and_refuses_extra_documents() -> None:
    raw = json.loads(Path("tests/fixtures/own-article-cdp.json").read_text())
    capture = Capture(
        id="job",
        url="https://example-forum.com/a",
        final_url="https://example-forum.com/a",
        title="Fixture article",
        http_status=200,
        headers={"content-type": "text/html"},
        snapshot=raw,
    )
    doc = document_from_capture(capture, ScrapeOptions())
    assert doc.ok and doc.tier == "connected_browser" and not doc.cached
    assert "| alpha | 42 |" in doc.markdown
    assert "```python\nx = 1\n  y = 2\n```" in doc.markdown
    assert "A hidden detail survives." in doc.markdown
    raw["documents"].append(raw["documents"][0])
    with pytest.raises(ValueError, match="one document"):
        document_from_capture(capture, ScrapeOptions())


@pytest.mark.parametrize("incomplete", [False, True])
def test_reply_says_the_page_was_still_loading(incomplete: bool) -> None:
    url = "https://example-forum.com/a"
    capture = Capture(
        id="job",
        url=url,
        final_url=url,
        http_status=200,
        incomplete=incomplete,
        snapshot=json.loads(Path("tests/fixtures/own-article-cdp.json").read_text()),
    )
    header = render_document(document_from_capture(capture, ScrapeOptions())).partition("---")[0]
    assert ("\nThe page was still loading when it was read" in header) is incomplete


@pytest.mark.parametrize(
    ("form", "status"),
    [
        (FORM, "blocked"),
        (FORM.replace("/visitor/challenge", "/next"), "ok"),
        (FORM.replace('type="hidden"', 'type="text"'), "ok"),
    ],
)
def test_connected_check_uses_form_structure_without_disclosing_fields(
    monkeypatch: pytest.MonkeyPatch, form: str, status: str
) -> None:
    form = form.replace('name="return"', 'name="return" value="PRIVATE_FIELD"')
    body = ("<title>Shop</title>" + PROMPT + form).encode()
    snapshot = layout_free_snapshot(RawResource(URL, URL, 200, {}, body, datetime.now(UTC)))
    monkeypatch.setattr("hearth.connected_browser.reader.decode_snapshot", lambda *a, **k: snapshot)
    capture = Capture(id="job", url=URL, final_url=URL, snapshot={"documents": [{"nodes": {}}]})
    doc = document_from_capture(capture, ScrapeOptions())
    assert doc.status == status
    assert "PRIVATE_FIELD" not in doc.model_dump_json()
    if status == "blocked":
        assert doc.block and doc.block.kind == "waf_generic"
        assert not doc.markdown and doc.stats.words == 0


def test_connected_challenge_marker_survives_script_redaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw = RawResource(
        URL,
        URL,
        200,
        {},
        b'<title>Shop</title><script src="/px-captcha.js"></script><main>Access check</main>',
        datetime.now(UTC),
    )
    snapshot = layout_free_snapshot(raw)
    monkeypatch.setattr("hearth.connected_browser.reader.decode_snapshot", lambda *a, **k: snapshot)
    capture = Capture(id="job", url=URL, final_url=URL, snapshot={"documents": [{"nodes": {}}]})
    doc = document_from_capture(capture, ScrapeOptions())
    assert doc.status == "blocked" and doc.block and doc.block.kind == "perimeterx"
    assert not doc.markdown and "px-captcha.js" not in doc.model_dump_json()


def test_deep_capture_is_refused_before_private_ancestors_are_flattened() -> None:
    capture = Capture(
        id="job",
        url="https://example-forum.com/a",
        final_url="https://example-forum.com/a",
        snapshot={
            "documents": [{"nodes": {"parentIndex": [-1, *range(129)]}}],
        },
    )
    with pytest.raises(ValueError, match="redaction limit"):
        document_from_capture(capture, ScrapeOptions())
    malformed = capture.model_copy(update={"snapshot": {"documents": [None]}})
    with pytest.raises(ValueError, match="document or nodes"):
        document_from_capture(malformed, ScrapeOptions())


async def test_revoke_then_regrant_during_extraction_cannot_release_old_capture(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started, release = asyncio.Event(), ThreadEvent()
    loop = asyncio.get_running_loop()

    def delayed(capture: Capture, options: ScrapeOptions, **page_kind: Any):
        # Pass the service's page-kind arguments through unchanged (product_page, listing).
        loop.call_soon_threadsafe(started.set)
        assert release.wait(3)
        return document_from_capture(capture, options, **page_kind)

    monkeypatch.setattr("hearth.connected_browser.service.document_from_capture", delayed)
    browser = ConnectedBrowser(PolicyGate(Settings()))
    hello = Hello(version=1, connected=True, origins=("https://example-forum.com",))
    session = browser.connect(hello)
    task = asyncio.create_task(browser.scrape("https://example-forum.com/a", ScrapeOptions()))
    command = await browser.next_command(session)
    capture = Capture(
        id=command["id"],
        url="https://example-forum.com/a",
        final_url="https://example-forum.com/a",
        http_status=200,
        snapshot=json.loads(
            await asyncio.to_thread(Path("tests/fixtures/own-article-cdp.json").read_text)
        ),
    )
    try:
        await browser.event(session, capture)
        await asyncio.wait_for(started.wait(), 2)
        await browser.event(session, Hello(version=1, connected=True, origins=()))
        await browser.event(session, hello)
    finally:
        release.set()
    result = await task
    assert result.status == "blocked" and not result.markdown
    await browser.close()


async def test_cancelled_read_releases_a_pending_policy_slot() -> None:
    gate = PolicyGate(Settings())
    url = "https://example-forum.com/a"
    # The pause must fit the read budget so that cancellation has a pending slot.
    gate.record_cooldown(url, "10", http_status=429)
    browser = ConnectedBrowser(gate)
    session = browser.connect(
        Hello(version=1, connected=True, origins=("https://example-forum.com",))
    )
    read = asyncio.create_task(browser.scrape(url, ScrapeOptions()))
    command = await browser.next_command(session)
    authorize = asyncio.create_task(
        browser.event(
            session,
            Authorize(
                id=command["id"],
                request="initial",
                url=url,
                method="GET",
            ),
        )
    )
    await asyncio.sleep(0)
    assert not authorize.done()
    read.cancel()
    with suppress(asyncio.CancelledError):
        await read
    await asyncio.wait_for(authorize, 1)
    assert not gate._active.get("example-forum.com", 0)
    await browser.close()


@pytest.mark.parametrize(
    "next_origin", ["https://example-forum.com", "https://docs.example-forum.com"]
)
async def test_overlapping_authorizations_release_previous_lease_before_next_admission(
    next_origin: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    origin = "https://example-forum.com"
    first_url, next_url = f"{origin}/a", f"{next_origin}/b"
    gate = PolicyGate(
        Settings(
            policy_defaults={
                "default_max_concurrency": 1,
                "default_min_interval_s": 0,
                "default_jitter_s": 0,
            }
        )
    )
    browser = ConnectedBrowser(gate)
    session = browser.connect(Hello(version=1, connected=True, origins=(origin, next_origin)))
    first_held, release_first = asyncio.Event(), asyncio.Event()
    next_started, next_admission = asyncio.Event(), asyncio.Event()
    active_at_next: list[int] = []
    original_slot = gate.slot

    @asynccontextmanager
    async def slot(url: str, *, connected: bool, deadline: float) -> AsyncIterator[Admission]:
        if url == next_url:
            active_at_next.append(gate._active["example-forum.com"])
            next_admission.set()
        async with original_slot(url, connected=connected, deadline=deadline) as admission:
            if url == first_url:
                first_held.set()
                await release_first.wait()
            yield admission

    monkeypatch.setattr(gate, "slot", slot)
    read = asyncio.create_task(browser.scrape(first_url, ScrapeOptions()))
    command = await browser.next_command(session)

    async def authorize(url: str, request: str) -> None:
        if url == next_url:
            next_started.set()
        await browser.event(
            session, Authorize(id=command["id"], url=url, request=request, method="GET")
        )

    first = asyncio.create_task(authorize(first_url, "first"))
    await first_held.wait()
    second = asyncio.create_task(authorize(next_url, "second"))
    try:
        await next_started.wait()
        release_first.set()
        await next_admission.wait()
        assert active_at_next == [0], "previous host lease still active at next admission"
        await asyncio.gather(first, second)
        decisions = [await browser.next_command(session) for _ in range(2)]
        assert [(d["request"], d["allow_filtered"]) for d in decisions] == [
            ("first", True),
            ("second", True),
        ]
    finally:
        read.cancel()
        await asyncio.gather(read, first, second, return_exceptions=True)
        await browser.close()
    assert not any(gate._active.values())


@pytest.mark.parametrize("pin", ["direct", "required-proxy"])
async def test_connected_cannot_bypass_transport_pins(pin: str) -> None:
    gate = PolicyGate(Settings(policy=(HostPolicy(host="example-forum.com", egress=pin),)))
    admission = await gate.allows_connected("https://example-forum.com/a")
    assert not admission.allowed


async def test_overlapping_connected_veto_cannot_be_relaxed(tmp_path: Path) -> None:
    (tmp_path / "machine-policy.toml").write_text(
        '[[policy]]\nhost="example-forum.com"\nconnected_browser=false\n'
    )
    gate = PolicyGate(
        Settings(policy=(HostPolicy(host="docs.example-forum.com", connected_browser=True),))
    )
    assert not (await gate.allows_connected("https://docs.example-forum.com/a")).allowed


async def test_zero_retry_after_retains_no_content() -> None:
    browser = ConnectedBrowser(PolicyGate(Settings()))
    session = browser.connect(
        Hello(version=1, connected=True, origins=("https://example-forum.com",))
    )
    task = asyncio.create_task(browser.scrape("https://example-forum.com/a", ScrapeOptions()))
    command = await browser.next_command(session)
    await browser.event(
        session, Failure(id=command["id"], reason="rate_limited", http_status=302, retry_after="0")
    )
    result = await task
    assert result.status == "blocked" and result.block and result.block.kind == "rate_limited"
    assert result.http_status == 302 and result.meta["retry_after"] == "0"
    assert not result.markdown
    await browser.close()


async def test_the_owner_can_lengthen_the_idle_limit() -> None:
    # `[connected_session] idle_minutes`: the default lapses after 15 minutes, which leaves
    # an automatic fallback usable for a quarter of an hour after each Connect click.
    hello = Hello(version=1, connected=True, origins=("https://example-forum.com",))
    longer = ConnectedBrowser(PolicyGate(Settings(connected_session={"idle_minutes": 480})))
    session = longer.connect(hello)
    longer._last_read -= 479 * 60
    assert longer.status()["connected"]
    longer._last_read -= 2 * 60
    assert not longer.status()["connected"]
    assert await longer.next_command(session) == {"type": "disconnect", "reason": "idle"}
    for minutes in (0, 1441, 15.5):
        with pytest.raises(ValidationError):
            Settings(connected_session={"idle_minutes": minutes})


@pytest.mark.parametrize(
    ("settings", "idle_s"),
    [(Settings(), 900), (Settings(connected_idle_seconds=5), 5)],
    ids=["default", "seconds"],
)
async def test_idle_connection_expires_but_an_active_read_keeps_it(
    settings: Settings, idle_s: int
) -> None:
    browser = ConnectedBrowser(PolicyGate(settings))
    hello = Hello(version=1, connected=True, origins=("https://example-forum.com",))
    session = browser.connect(hello)
    browser._last_read -= idle_s - 1
    assert browser.status()["connected"]
    browser._last_read -= 2
    assert not browser.status()["connected"]
    assert await browser.next_command(session) == {"type": "disconnect", "reason": "idle"}
    assert not browser.status()["connected"]
    session = browser.connect(hello)
    task = asyncio.create_task(browser.scrape("https://example-forum.com/a", ScrapeOptions()))
    await asyncio.sleep(0)
    browser._last_read -= idle_s + 1
    command = await browser.next_command(session)
    assert command["type"] == "read"
    browser.invalid_event()
    assert (await task).status == "error"
    assert browser.status()["connected"]
    await browser.close()


async def test_repeated_cancellation_cannot_wedge_connected_reader() -> None:
    browser = ConnectedBrowser(PolicyGate(Settings()))
    session = browser.connect(
        Hello(version=1, connected=True, origins=("https://example-forum.com",))
    )
    task = asyncio.create_task(browser.scrape("https://example-forum.com/a", ScrapeOptions()))
    await browser.next_command(session)
    await browser.event(
        session,
        Authorize(
            id=browser._read.id, request="lease", url="https://example-forum.com/a", method="GET"
        ),
    )
    assert (await browser.next_command(session))["allow_filtered"]
    condition = browser.gate._conditions["example-forum.com"]
    await condition.acquire()
    try:
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
    finally:
        condition.release()
    with suppress(asyncio.CancelledError):
        await task
    assert browser._read is None and browser.gate._active["example-forum.com"] == 0
    await browser.close()


async def test_redirect_retry_after_cools_only_the_admitted_destination() -> None:
    now = 100.0
    gate = PolicyGate(Settings(), clock=lambda: now)
    browser = ConnectedBrowser(gate)
    start, destination = "https://example-forum.com/a", "https://docs.example-forum.com/a"
    session = browser.connect(
        Hello(
            version=1,
            connected=True,
            origins=("https://example-forum.com", "https://docs.example-forum.com"),
        )
    )
    task = asyncio.create_task(browser.scrape(start, ScrapeOptions()))
    command = await browser.next_command(session)
    await browser.event(
        session, Authorize(id=command["id"], request="redirect", url=destination, method="GET")
    )
    assert (await browser.next_command(session))["allow_filtered"]
    await browser.event(
        session, Failure(id=command["id"], reason="rate_limited", http_status=302, retry_after="60")
    )
    result = await task
    assert result.status == "blocked" and result.final_url == destination
    now += 2
    deadline = asyncio.get_running_loop().time() + 30
    pause = gate.cooldown_past(destination, deadline)
    assert pause and pause.address == destination and "58 s" in pause.block.evidence
    assert gate.cooldown_past(start, deadline) is None
    assert gate.cooldown_past("https://docs.example-forum.com/b", deadline) is None
    async with asyncio.timeout(1):
        repeat = await browser.scrape(destination, ScrapeOptions(timeout_s=30))
    assert repeat.block and f"Address {destination} asked to wait" in repeat.block.evidence
    await browser.close()


@pytest.mark.parametrize("handoff", ["disconnect", "reload"])
async def test_handoff_during_admission_does_not_dispatch_a_read(
    monkeypatch: pytest.MonkeyPatch,
    handoff: str,
) -> None:
    browser = ConnectedBrowser(PolicyGate(Settings()))
    admitted, resume = asyncio.Event(), asyncio.Event()
    original = browser.gate.allows_connected

    async def delayed(url: str):
        decision = await original(url)
        admitted.set()
        await resume.wait()
        return decision

    monkeypatch.setattr(browser.gate, "allows_connected", delayed)
    session = browser.connect(
        Hello(version=1, connected=True, origins=("https://example-forum.com",)), resumable=True
    )
    task = asyncio.create_task(browser.scrape("https://example-forum.com/a", ScrapeOptions()))
    await admitted.wait()
    if handoff == "disconnect":
        await browser.close()
    else:
        stage = stage_path(paths())
        stage.mkdir(parents=True)
        (stage / "build").write_text("b" * 64)
        assert (await browser.next_command(session))["type"] == "session"
        await browser.event(session, BuildReport(type="build", running="a" * 64, manifest="a" * 64))
        assert (await browser.next_command(session))["type"] == "reload"
    resume.set()
    result = await asyncio.wait_for(task, 1)
    assert result.status == "error" and "unavailable" in (result.error or "")
    assert browser._read is None


async def test_transport_resume_keeps_idle_deadline_and_new_grants_only() -> None:
    owner = Hello(version=1, connected=True, origins=("https://example-forum.com",))
    browser = ConnectedBrowser(PolicyGate(Settings()))
    first = browser.connect(owner, resumable=True)
    lease = await browser.next_command(first)
    assert lease["type"] == "session" and isinstance(lease["resume"], str)
    await browser.close(transport_lost=True)

    restarted = ConnectedBrowser(PolicyGate(Settings()))
    resume = Hello(version=1, connected=True, origins=(), resume=lease["resume"])
    session = restarted.connect(resume, resumable=True)
    assert await restarted.next_command(session) == lease
    assert restarted.status()["origins"] == ()
    with pytest.raises(ValueError, match="ended"):
        restarted.check_session(first)
    await restarted.close(transport_lost=True)
    # A CLI disconnect can reach the replacement before the extension's first retry.
    replacement = ConnectedBrowser(PolicyGate(Settings()))
    await replacement.close()
    with pytest.raises(Ended):
        replacement.connect(resume, resumable=True)


async def test_resume_refuses_expired_and_unknown_leases(monkeypatch: pytest.MonkeyPatch) -> None:
    browser = ConnectedBrowser(PolicyGate(Settings(connected_session={"idle_minutes": 1})))
    owner = Hello(version=1, connected=True)
    first = browser.connect(owner, resumable=True)
    announced = await browser.next_command(first)
    await browser.close(transport_lost=True)
    with pytest.raises(Ended):
        browser.connect(owner.model_copy(update={"resume": "0" * 32}), resumable=True)
    expiry = announced["expires"]
    assert isinstance(expiry, int)
    monkeypatch.setattr(time, "time", lambda: expiry / 1000 + 1)
    with pytest.raises(Ended):
        browser.connect(owner.model_copy(update={"resume": announced["resume"]}), resumable=True)


async def test_keepalive_recovery_preserves_activity_when_startup_consent_ends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(connected_keepalive={"enabled": True})
    browser = ConnectedBrowser(PolicyGate(settings))
    owner = Hello(version=1, connected=True)
    session = browser.connect(owner, resumable=True)
    await browser.event(session, Profile(type="profile", startup=True))
    ticket = await browser.next_command(session)
    await browser.close(transport_lost=True)

    later = time.time() + 48 * 3600
    monkeypatch.setattr(time, "time", lambda: later)
    recovered = browser.connect(
        owner.model_copy(update={"resume": ticket["resume"]}),
        resumable=True,
        keepalive_profile=True,
    )
    assert browser.status()["kept"]
    await browser.event(recovered, Profile(type="profile", startup=False))
    assert await browser.next_command(recovered) == {"type": "disconnect", "reason": "idle"}
