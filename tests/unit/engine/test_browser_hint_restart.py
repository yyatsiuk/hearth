"""A TLS client-hint restart can pause twice before the first document GET is sent."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from playwright.async_api import Page

from hearth.config import PolicySettings, Settings
from hearth.egress.bridge import ProxyBridge
from hearth.engine.browser.fetch import BrowserFetch
from hearth.policy.gate import PolicyGate
from hearth.policy.host_pause import HostCooldown
from hearth.ports import Admission, Gatekeeper
from hearth.reading.request_budget import RequestBudget
from tests.support.engine_defaults import SchemeGate

URL = "https://example-forum.com/article"


class _Gate(SchemeGate):
    def __init__(self) -> None:
        self.turns = 0
        self.allowed = True

    async def allows(self, url: str) -> Admission:
        return Admission(allowed=self.allowed)

    @asynccontextmanager
    async def slot(self, url: str) -> AsyncIterator[Admission]:
        self.turns += 1
        yield await self.allows(url)


def _pause(identifier: str, *, hint: bool = False, **fields: Any) -> dict[str, Any]:
    headers = {"Sec-CH-UA": "fixture"}
    if hint:
        headers["Sec-CH-UA-Full-Version-List"] = "fixture"
    return {
        "requestId": identifier,
        "networkId": "navigation",
        "request": {"url": URL, "method": "GET", "headers": headers},
        "frameId": "main",
        "resourceType": "Document",
        **fields,
    }


def _reader(gate: Gatekeeper) -> BrowserFetch:
    reader = BrowserFetch(Mock(spec=Page), gate, URL, proxy=Mock(spec=ProxyBridge))
    reader._main_frame = "main"
    return reader


@pytest.mark.parametrize("allowed", [True, False], ids=["same-turn", "policy-changed"])
async def test_unsent_hint_restart_keeps_the_turn_and_checks_policy(allowed: bool) -> None:
    gate, session = _Gate(), AsyncMock()
    reader = _reader(gate)
    try:
        await reader._handle(_pause("before-tunnel"), session)
        gate.allowed = allowed
        await reader._handle(_pause("with-hints", hint=True), session)
        assert gate.turns == 1
        if not allowed:
            assert isinstance(reader.failure, PermissionError)
            assert session.send.await_args.args[0] == "Fetch.failRequest"
            return
        # The old Fetch ID cannot answer the navigation. Only the replacement can.
        await reader._handle(_pause("before-tunnel", responseStatusCode=204), session)
        assert reader.response is None
        await reader._handle(_pause("with-hints", responseStatusCode=200), session)
        assert reader.response == (200, {})
    finally:
        await reader._release_main()


@pytest.mark.parametrize(
    "difference",
    [
        "response",
        "sent",
        "reload",
        "redirect",
        "url",
        "method",
        "first-post",
        "no-id",
        "no-hint",
        "http",
    ],
)
async def test_a_new_or_sent_request_needs_its_own_turn(difference: str) -> None:
    gate, session = _Gate(), AsyncMock()
    reader = _reader(gate)
    first, second = _pause("first"), _pause("next", hint=difference != "no-hint")
    if difference == "first-post":
        first["request"]["method"] = "POST"
    if difference == "http":
        for pause in (first, second):
            pause["request"]["url"] = URL.replace("https:", "http:")
    if difference == "no-id":
        first.pop("networkId")
    try:
        await reader._handle(first, session)
        if difference == "response":
            # Critical-CH in the origin response restarts the same Network ID after a GET.
            await reader._handle(_pause("first", responseStatusCode=200), session)
        elif difference == "sent":
            reader._request_extra({"requestId": "navigation"})
        elif difference == "reload":
            second["networkId"] = "another-navigation"
        elif difference == "redirect":
            second["redirectedRequestId"] = "first"
        elif difference == "url":
            second["request"]["url"] += "/elsewhere"
        elif difference == "method":
            second["request"]["method"] = "POST"
        elif difference == "no-id":
            second.pop("networkId")
        await reader._handle(second, session)
        assert gate.turns == 2
    finally:
        await reader._release_main()


@pytest.mark.parametrize("kind", ["Fetch", "Document"])
async def test_a_page_that_may_only_read_sends_nothing_and_stays_readable(kind: str) -> None:
    gate, session = _Gate(), AsyncMock()
    reader = _reader(gate)
    reader.reads_only = True
    sent = _pause("sent", resourceType=kind)
    sent["request"]["method"] = "POST"
    await reader._handle(sent, session)
    assert [call.args[0] for call in session.send.await_args_list] == ["Fetch.failRequest"]
    assert reader.failure is None
    assert gate.turns == 0


async def test_network_error_pause_is_a_response_without_a_new_request() -> None:
    gate, session = _Gate(), AsyncMock()
    reader = _reader(gate)
    try:
        await reader._handle(_pause("attempt"), session)
        await reader._handle(_pause("attempt", responseErrorReason="ConnectionClosed"), session)
        assert gate.turns == 1
        assert reader.response is None
        await reader._handle(_pause("retry", hint=True), session)
        assert gate.turns == 2
    finally:
        await reader._release_main()


async def test_hint_restart_obeys_a_new_host_cooldown() -> None:
    gate = PolicyGate(Settings(policy_defaults=PolicySettings(allow_private_hosts=True)))
    session = AsyncMock()
    async with RequestBudget(5, exclude_queue=False):
        reader = _reader(gate)
        try:
            await reader._handle(_pause("before-tunnel"), session)
            gate.record_cooldown(URL + "/sibling", "60", http_status=429)
            await reader._handle(_pause("with-hints", hint=True), session)
            assert isinstance(reader.failure, HostCooldown)
            assert session.send.await_args.args[0] == "Fetch.failRequest"
        finally:
            await reader._release_main()


async def test_redirect_takes_a_turn_and_its_unsent_destination_can_restart() -> None:
    gate, session = _Gate(), AsyncMock()
    reader = _reader(gate)
    try:
        await reader._handle(_pause("source"), session)
        destination = _pause("destination", redirectedRequestId="source")
        restart = _pause("with-hints", hint=True)
        for event in (destination, restart):
            event["request"]["url"] = "https://destination.example.test/page"
            await reader._handle(event, session)
        assert gate.turns == 2
    finally:
        await reader._release_main()


async def test_send_reported_during_policy_check_needs_another_turn() -> None:
    gate, session = _Gate(), AsyncMock()
    reader = _reader(gate)
    try:
        await reader._handle(_pause("first"), session)

        async def allows(url: str) -> Admission:
            reader._request_extra({"requestId": "navigation"})
            return Admission(allowed=True)

        gate.allows = allows  # type: ignore[method-assign]
        await reader._handle(_pause("with-hints", hint=True), session)
        assert gate.turns == 2
    finally:
        await reader._release_main()
