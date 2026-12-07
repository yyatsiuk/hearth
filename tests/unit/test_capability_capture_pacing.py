"""Pacing and policy on an independent browser capture."""

import asyncio
import json
import time
from collections import defaultdict
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from evals.capability.capture_routes import Routes
from evals.capability.network import Network, Rules
from playwright.async_api import Error


def event(
    kind: str,
    identifier: str,
    *,
    host: str = "draw.example",
    method: str = "GET",
    frame: str = "top",
) -> dict[str, Any]:
    return {
        "frameId": frame,
        "requestId": identifier,
        "networkId": identifier,
        "resourceType": kind,
        "request": {"url": f"https://{host}/item", "method": method},
    }


async def test_only_top_level_navigations_wait_for_the_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(time, "sleep", Mock(side_effect=AssertionError("blocked route thread")))
    net = Network(tmp_path, Rules((), frozenset(), (("draw.example", 4.0),), default_limit=1))
    now = 20.0
    waits = []
    release = asyncio.Event()
    sleeping = asyncio.Event()

    async def sleep(delay: float) -> None:
        nonlocal now
        waits.append(delay)
        sleeping.set()
        await release.wait()
        now += delay

    browser = AsyncMock()
    routes = Routes(net, browser, clock=lambda: now, sleep=sleep)
    monkeypatch.setattr(routes.documents, "_listen", AsyncMock())
    routes.documents.created({"targetInfo": {"targetId": "top"}})
    net.last["draw.example"] = now - 1
    first = asyncio.create_task(routes.handle(event("Document", "first")))
    second = asyncio.create_task(routes.handle(event("Document", "second")))
    await asyncio.wait_for(sleeping.wait(), timeout=1)
    assert waits == [3.0]
    browser.send.assert_not_awaited()
    for kind in ("Script", "Stylesheet", "Image", "Font", "Fetch", "XHR", "Document"):
        await routes.handle(event(kind, "child", frame="child"))
        browser.send.assert_awaited_with("Fetch.continueRequest", {"requestId": "child"})
    other = asyncio.create_task(routes.handle(event("Document", "other", host="other.example")))
    await asyncio.sleep(0)
    browser.send.assert_awaited_with("Fetch.continueRequest", {"requestId": "other"})
    routes.documents.done(("top", "other"))
    await other
    assert waits == [3.0] and net.last["draw.example"] == 19.0
    release.set()
    await asyncio.sleep(0)
    browser.send.assert_awaited_with("Fetch.continueRequest", {"requestId": "first"})
    routes.documents.done(("top", "first"))
    await first
    await asyncio.sleep(0)
    browser.send.assert_awaited_with("Fetch.continueRequest", {"requestId": "second"})
    assert waits == [3.0, 4.0]
    routes.documents.done(("top", "second"))
    await second


async def test_resources_cannot_bypass_capture_policy(tmp_path: Path) -> None:
    browser = AsyncMock()
    routes = Routes(Network(tmp_path, Rules(("denied.example",), frozenset())), browser)
    for blocked in (
        event("Script", "blocked", host="denied.example"),
        event("Fetch", "blocked", method="POST"),
        event("Media", "blocked"),
    ):
        await routes.handle(blocked)
        browser.send.assert_awaited_with(
            "Fetch.failRequest", {"requestId": "blocked", "errorReason": "BlockedByClient"}
        )
    socket = AsyncMock()
    await routes.close_socket(socket)
    socket.close.assert_awaited_once()
    assert routes.suppressed == 4 and not routes.errors


async def test_untrackable_navigation_is_aborted_without_holding_a_slot(tmp_path: Path) -> None:
    browser = AsyncMock()
    routes = Routes(Network(tmp_path, Rules((), frozenset())), browser)
    routes.documents.created({"targetInfo": {"targetId": "top"}})
    nav = event("Document", "nav")
    del nav["networkId"]
    await routes.handle(nav)
    browser.send.assert_awaited_once_with(
        "Fetch.failRequest", {"requestId": "nav", "errorReason": "BlockedByClient"}
    )
    assert "Network ID" in str(routes.errors[0]) and not routes.slots


async def test_cancelled_asset_does_not_invalidate_the_snapshot(tmp_path: Path) -> None:
    browser = AsyncMock()
    routes = Routes(Network(tmp_path, Rules((), frozenset())), browser)
    error = Error(
        "CDPSession.send: Protocol error (Fetch.continueRequest): Invalid InterceptionId."
    )
    browser.send.side_effect = error
    await routes.handle(event("Image", "gone"))
    assert not routes.errors
    failure = Error("browser connection lost")
    browser.send.side_effect = failure
    await routes.handle(event("Image", "broken"))
    assert routes.errors == [failure]


def resumes(browser: AsyncMock) -> defaultdict[str, asyncio.Event]:
    resumed: defaultdict[str, asyncio.Event] = defaultdict(asyncio.Event)

    async def send(method: str, params: dict[str, Any]) -> None:
        if method == "Fetch.continueRequest":
            resumed[params["requestId"]].set()

    browser.send.side_effect = send
    return resumed


async def test_a_later_document_in_the_target_releases_one_whose_finish_was_lost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    net = Network(tmp_path, Rules((), frozenset(), (("draw.example", 4.0),), default_limit=1))
    now = 20.0
    waits = []

    async def sleep(delay: float) -> None:
        nonlocal now
        waits.append(delay)
        now += delay

    browser = AsyncMock()
    resumed = resumes(browser)
    routes = Routes(net, browser, clock=lambda: now, sleep=sleep)
    monkeypatch.setattr(routes.documents, "_listen", AsyncMock())
    for target in ("top", "popup"):
        routes.documents.created({"targetInfo": {"targetId": target}})
    routes.documents.sessions["popup-session"] = "popup"
    page = asyncio.create_task(routes.handle(event("Document", "page", host="other.example")))
    await asyncio.wait_for(resumed["page"].wait(), timeout=1)
    landed = asyncio.create_task(routes.handle(event("Document", "landed", frame="popup")))
    await asyncio.wait_for(resumed["landed"].wait(), timeout=1)
    # Chromium answers the document but never reports its loadingFinished.
    response = {"method": "Network.responseReceived", "params": {"requestId": "landed"}}
    routes.documents.message({"sessionId": "popup-session", "message": json.dumps(response)})
    complete = asyncio.create_task(routes.handle(event("Document", "complete", frame="popup")))
    await asyncio.wait_for(resumed["complete"].wait(), timeout=1)
    await asyncio.wait_for(landed, timeout=1)
    assert waits == [4.0] and net.last["draw.example"] == 24.0
    assert ("top", "page") in routes.documents.inflight and not page.done()
    routes.documents.done(("popup", "complete"))
    routes.documents.done(("top", "page"))
    await asyncio.gather(complete, page)
