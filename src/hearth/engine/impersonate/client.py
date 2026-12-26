"""One-hop native requests through Hearth's policy-enforcing loopback bridge."""

import asyncio
import sys
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

from curl_cffi import CurlHttpVersion, CurlOpt
from curl_cffi.requests import AsyncSession
from curl_cffi.requests.exceptions import Timeout

from hearth.egress.bridge import ProxyBridge
from hearth.egress.context import record_route
from hearth.egress.dispatch import DISPATCH_HEADER, OriginDispatch
from hearth.engine.detect.verdict import detect
from hearth.engine.direct.client import DirectClient, RawResource, content_kind, redirect_target
from hearth.engine.impersonate.body import HeaderBody, HeadersComplete
from hearth.ports import Gatekeeper
from hearth.reading.request_budget import current_budget, network_slot
from hearth.reading.request_feedback import RequestFeedback


class BrowserHTTPClient(DirectClient):
    """Reuse DirectClient's admitted redirect loop without a second HTTPX connection pool."""

    def __init__(self, gate: Gatekeeper, *, verify: str | Literal[True] = True) -> None:
        self.gate, self.verify = gate, verify

    async def close(self) -> None:
        pass  # Every native session and bridge belong to one request's context.

    async def _request(
        self, url: str, transport_timeout: float, max_bytes: int | None, headers: Mapping[str, str]
    ) -> RawResource:
        async with network_slot(self.gate, url) as lease:
            if not lease.admission.allowed or not lease.admission.retry_on_block:
                raise PermissionError(lease.admission.reason or "Redirect denied by policy")
            feedback = RequestFeedback(self.gate, url, current_budget.get())

            def headers_seen(status: int, seen: dict[str, str]) -> None:
                lease.answered()
                feedback.headers(status, seen, responding_url=redirect_target(url, status, seen))

            body = HeaderBody(max_bytes, headers_seen, url)
            bridge = await ProxyBridge(self.gate).start()
            dispatched = False

            async def once() -> None:
                nonlocal dispatched
                if dispatched:
                    raise ValueError("Native transport attempted another connection")
                dispatched = True
                await lease.acknowledge()

            try:
                await bridge.validate(url)
                record_route(lease.admission.egress)
                proxy = bridge.proxy
                parsed = urlsplit(url)
                proxy_url = (
                    urlunsplit((parsed.scheme, parsed.netloc, "", "", ""))
                    if parsed.scheme == "https"
                    else url
                )
                lease.expect_reply()
                with bridge.dispatch(proxy_url, once) as (token, hook):
                    async with (
                        AsyncSession(
                            trust_env=False,
                            retry=0,
                            curl_options={
                                CurlOpt.HEADERFUNCTION: body.header,
                                CurlOpt.SUPPRESS_CONNECT_HEADERS: 1,
                                CurlOpt.NOPROXY: "",
                                # CURLHEADER_SEPARATE: only the bridge sees the dispatch token.
                                CurlOpt.HEADEROPT: 1,
                                CurlOpt.PROXYHEADER: [f"{DISPATCH_HEADER}: {token}".encode()],
                            },
                        ) as session,
                        _check_hook(hook),
                    ):
                        with suppress(HeadersComplete):
                            await session.get(
                                url,
                                headers=dict(headers),
                                timeout=transport_timeout,
                                allow_redirects=False,
                                proxy=proxy["server"],
                                proxy_auth=(proxy["username"], proxy["password"]),
                                verify=self.verify,
                                impersonate="chrome152_macos"
                                if sys.platform == "darwin"
                                else "chrome152",
                                http_version=CurlHttpVersion.V2TLS,
                                content_callback=body.content,
                                discard_cookies=True,
                            )
                bridge.check()
                return _resource(url, body, feedback)
            except asyncio.CancelledError as exc:
                feedback.failure(exc)
                raise
            except Exception as exc:
                bridge.check()
                failure = (
                    TimeoutError("Browser HTTP request timed out")
                    if isinstance(exc, Timeout)
                    else exc
                )
                feedback.failure(failure)
                if failure is not exc:
                    raise failure from exc
                raise
            finally:
                await bridge.close()


def _resource(url: str, body: HeaderBody, feedback: RequestFeedback) -> RawResource:
    headers = {
        key: value
        for key, value in body.headers.items()
        if key not in {"content-encoding", "content-length"}
    }
    raw = RawResource(url, url, body.status, headers, bytes(body.body), datetime.now(UTC))
    kind = content_kind(raw.body, raw.headers.get("content-type", ""))
    verdict = detect(
        raw.status,
        raw.headers,
        url,
        "",
        raw.body.decode("utf-8", errors="replace") if kind not in {"pdf", "binary"} else "",
        "",
    )
    feedback.record(verdict.status, raw.status)
    return raw


@asynccontextmanager
async def _check_hook(hook: OriginDispatch) -> AsyncIterator[None]:
    try:
        yield
    finally:
        hook.check()
