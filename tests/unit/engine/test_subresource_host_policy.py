"""Unpaced browser resources still cross the real per-host deny boundary."""

from types import SimpleNamespace
from typing import Any

import pytest

from hearth.config import HostPolicy, PolicySettings, Settings
from hearth.engine.browser_fetch import BrowserFetch
from hearth.policy.gate import PolicyGate


@pytest.mark.parametrize("resource", ["Script", "Stylesheet", "Image"])
async def test_denied_subresource_host_is_refused_without_a_scheduler_slot(resource: str) -> None:
    gate = PolicyGate(
        Settings(
            policy_defaults=PolicySettings(allow_private_hosts=True),
            policy=(HostPolicy(host="example-forum.com", deny=True),),
        )
    )
    commands: list[tuple[str, dict[str, Any]]] = []

    async def send(method: str, params: dict[str, Any]) -> dict[str, Any]:
        commands.append((method, params))
        return {}

    fetch = BrowserFetch(SimpleNamespace(), gate, "http://127.0.0.1/article")
    for identifier, host in (("denied", "example-forum.com"), ("allowed", "127.0.0.1")):
        await fetch._handle(
            {
                "requestId": identifier,
                "request": {"url": f"http://{host}/asset"},
                "resourceType": resource,
                "frameId": "main",
            },
            SimpleNamespace(send=send),
        )
    assert (
        "Fetch.failRequest",
        {"requestId": "denied", "errorReason": "BlockedByClient"},
    ) in commands
    assert ("Fetch.continueRequest", {"requestId": "denied"}) not in commands
    assert ("Fetch.continueRequest", {"requestId": "allowed"}) in commands
    assert not gate._active and not gate._last_start
