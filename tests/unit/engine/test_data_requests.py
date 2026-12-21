"""Which requests the page makes count as data it is waiting for while it shows an empty result."""

import time
from types import SimpleNamespace
from typing import Any

import pytest

from hearth.config import HostPolicy, PolicySettings, Settings
from hearth.engine.browser.fetch import BrowserFetch
from hearth.policy.gate import PolicyGate

PAGE = "http://127.0.0.1/results"
SAME = "http://127.0.0.1/data"
OTHER = "http://127.0.0.1:9000/data"
FRAME = "main"


def reader(ad_hosts: frozenset[str] = frozenset()) -> BrowserFetch:
    gate = PolicyGate(
        Settings(
            policy_defaults=PolicySettings(allow_private_hosts=True),
            policy=(HostPolicy(host="example-forum.com", deny=True),),
        )
    )
    fetch = BrowserFetch(SimpleNamespace(), gate, PAGE, ad_hosts=ad_hosts)
    fetch._main_frame = FRAME
    return fetch


def sent(
    fetch: BrowserFetch,
    url: str,
    *,
    identifier: str = "net-1",
    kind: str = "Fetch",
    method: str = "GET",
    frame: str = FRAME,
) -> None:
    fetch._request_sent(
        {
            "requestId": identifier,
            "frameId": frame,
            "type": kind,
            "documentURL": PAGE,
            "request": {"url": url, "method": method},
        }
    )


def finished(fetch: BrowserFetch, identifier: str = "net-1") -> None:
    fetch._data_finished({"requestId": identifier})


@pytest.mark.parametrize("url", [SAME, OTHER], ids=["same-origin", "other-origin"])
@pytest.mark.parametrize("kind", ["Fetch", "XHR"])
def test_a_data_get_is_pending_until_it_ends_and_its_render_callback_has_run(
    url: str, kind: str
) -> None:
    fetch = reader()
    assert not fetch.data_pending()
    sent(fetch, url, kind=kind)
    assert fetch.data_pending()
    finished(fetch)
    assert fetch.data_pending()  # the page may still be drawing the answer
    fetch._data_finished_at = time.monotonic() - 1
    assert not fetch.data_pending()


@pytest.mark.parametrize(
    ("kind", "method", "frame"),
    [
        ("Fetch", "POST", FRAME),
        ("XHR", "PUT", FRAME),
        ("Image", "GET", FRAME),
        ("Script", "GET", FRAME),
        ("Ping", "GET", FRAME),
        ("Preflight", "OPTIONS", FRAME),
        ("Fetch", "GET", "advert-frame"),
    ],
    ids=["post", "put", "image", "script", "ping", "preflight", "other-frame"],
)
def test_other_traffic_is_not_data_the_page_waits_for(kind: str, method: str, frame: str) -> None:
    fetch = reader()
    sent(fetch, OTHER, kind=kind, method=method, frame=frame)
    assert not fetch.data_pending()


async def _paused(fetch: BrowserFetch, url: str, identifier: str = "net-1") -> list[str]:
    commands: list[str] = []

    async def send(method: str, params: dict[str, Any]) -> dict[str, Any]:
        commands.append(method)
        return {}

    await fetch._handle(
        {
            "requestId": f"interception-{identifier}",
            "networkId": identifier,
            "request": {"url": url},
            "resourceType": "Fetch",
            "frameId": FRAME,
        },
        SimpleNamespace(send=send),
    )
    return commands


async def test_a_request_policy_admitted_stays_pending() -> None:
    fetch = reader()
    sent(fetch, OTHER)
    assert await _paused(fetch, OTHER) == ["Fetch.continueRequest"]
    assert fetch.data_pending()


@pytest.mark.parametrize(
    ("url", "ad_hosts"),
    [
        ("http://example-forum.com/data", frozenset()),
        ("http://tracker.test/collect", frozenset({"tracker.test"})),
    ],
    ids=["denied-by-policy", "listed-ad-host"],
)
async def test_a_request_hearth_refuses_is_never_data_the_page_waits_for(
    url: str, ad_hosts: frozenset[str]
) -> None:
    fetch = reader(ad_hosts)
    sent(fetch, url)
    assert await _paused(fetch, url) == ["Fetch.failRequest"]
    assert not fetch.data_pending()
    finished(fetch)  # Chrome reports the failure; it starts no render grace
    assert not fetch.data_pending()


def test_a_redirect_that_reuses_the_request_id_is_tracked_again() -> None:
    fetch = reader()
    sent(fetch, OTHER)
    finished(fetch)
    fetch._data_finished_at = time.monotonic() - 1
    sent(fetch, "http://example-forum.com/other", kind="Fetch", method="POST")
    assert not fetch.data_pending()
    sent(fetch, OTHER, identifier="net-2")
    assert fetch.data_pending()
