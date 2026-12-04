"""An http address that redirects to https on another public host is followed, a redirect to a
private address is still refused, and a refusal inside hearth is never a network problem."""

from typing import cast

import httpx
import pytest
from playwright.async_api import Error, Page

from hearth.config import HostPolicy, PolicySettings, Settings
from hearth.engine.browser.fetch import BrowserFetch, _Header, _Paused, _Request
from hearth.engine.direct.client import DirectClient
from hearth.engine.ladder import outcomes
from hearth.policy.gate import PolicyGate

START = "http://www.example-forum.org/district/bridge-toolkit"
PUBLIC_TARGET = "https://example-forum.com/district/bridge-toolkit"
PRIVATE_TARGET = "http://intranet.example-forum.org/admin"
_ADDRESSES = {
    "www.example-forum.org": ("93.184.216.34",),
    "example-forum.com": ("93.184.216.35",),
    "intranet.example-forum.org": ("10.0.0.7",),
}


def _gate(*rules: HostPolicy) -> PolicyGate:
    async def resolve(host: str) -> tuple[str, ...]:
        return _ADDRESSES[host]

    settings = Settings(
        policy_defaults=PolicySettings(default_jitter_s=0, default_min_interval_s=0),
        policy=rules,
    )
    return PolicyGate(settings, resolver=resolve)


class _PublicPeer:
    """The connected server's address, as an httpx network stream reports it."""

    def get_extra_info(self, key: str) -> tuple[str, int]:
        return ("93.184.216.35", 443)


def _redirect(target: str) -> _Paused:
    return _Paused(
        requestId="interception-1",
        request=_Request(url=START, method="GET"),
        resourceType="Document",
        frameId="",
        responseStatusCode=302,
        responseHeaders=(_Header(name="Location", value=target),),
    )


@pytest.mark.parametrize("target", [PUBLIC_TARGET, PRIVATE_TARGET])
async def test_plain_http_follows_a_public_https_redirect_and_refuses_a_private_one(
    target: str,
) -> None:
    requested: list[str] = []

    async def transport(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        peer = {"network_stream": _PublicPeer()}
        if str(request.url) == START:
            return httpx.Response(302, headers={"location": target}, extensions=peer)
        html = {"content-type": "text/html"}
        return httpx.Response(200, headers=html, text="<p>Toolkit</p>", extensions=peer)

    async with DirectClient(_gate(), transport=httpx.MockTransport(transport)) as client:
        if target == PRIVATE_TARGET:
            with pytest.raises(PermissionError, match="Private or non-public"):
                await client.fetch(START, timeout=5)
        else:
            raw = await client.fetch(START, timeout=5)
            assert (raw.status, raw.final_url) == (200, PUBLIC_TARGET)
    # The private address is refused before it is asked.
    assert requested == ([START] if target == PRIVATE_TARGET else [START, PUBLIC_TARGET])


async def test_browser_redirect_guard_names_the_refused_target() -> None:
    reader = BrowserFetch(cast(Page, None), _gate(), START)
    await reader._check_redirect(_redirect(PUBLIC_TARGET))  # admitted: no exception
    with pytest.raises(PermissionError) as private:
        await reader._check_redirect(_redirect(PRIVATE_TARGET))
    assert PRIVATE_TARGET in str(private.value)
    doc = outcomes.error(START, str(private.value), refused=True)
    assert doc.block and doc.block.kind == "private_address"

    denied = BrowserFetch(
        cast(Page, None), _gate(HostPolicy(host="example-forum.com", deny=True)), START
    )
    with pytest.raises(PermissionError) as policy:
        await denied._check_redirect(_redirect(PUBLIC_TARGET))
    doc = outcomes.error(START, str(policy.value), refused=True)
    assert doc.block and doc.block.kind == "policy_refused"
    assert PUBLIC_TARGET in doc.block.evidence
    assert "network" not in doc.block.suggestion.replace("not a network fault", "")


def test_chromes_own_block_is_named_and_is_not_a_network_problem() -> None:
    reader = BrowserFetch(cast(Page, None), _gate(), START)
    upgraded = START.replace("http://", "https://")
    # Chrome's internal redirect for its http -> https upgrade, as Network.requestWillBeSent.
    reader._request_sent(
        {
            "frameId": "",
            "requestId": "1",
            "type": "Document",
            "request": {"url": upgraded, "method": "GET"},
            "redirectResponse": {
                "status": 307,
                "headers": {"Location": upgraded, "Non-Authoritative-Reason": "HttpsUpgrades"},
            },
        }
    )
    assert reader.client_block(Error(f"Page.goto: net::ERR_NAME_NOT_RESOLVED at {START}")) is None
    refusal = reader.client_block(Error(f"Page.goto: net::ERR_BLOCKED_BY_CLIENT at {START}"))
    assert refusal is not None
    doc = outcomes.error(START, str(refusal), refused=True)
    assert doc.block and doc.block.kind == "browser_refused"
    assert upgraded in doc.block.evidence
    assert "network connection" not in doc.block.suggestion
    # Without the reader's account, Chrome's bare error still is not called a network fault.
    bare = outcomes.error(START, f"Page.goto: net::ERR_BLOCKED_BY_CLIENT at {START}")
    assert bare.block and bare.block.kind == "browser_refused"
