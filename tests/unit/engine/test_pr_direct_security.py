"""Regressions for bounded transport, connected-peer admission and rate-limit detection."""

import ipaddress
from collections.abc import AsyncIterator

import httpx
import pytest
import zstandard

from hearth.engine.detect.verdict import detect
from hearth.engine.direct.client import DirectClient
from tests.support.engine_defaults import SchemeGate


class Payload(httpx.AsyncByteStream):
    def __init__(self, body: bytes) -> None:
        self.body = body
        self.read = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        self.read = True
        yield self.body


async def test_item1_encoded_response_is_refused_before_decoder_runs() -> None:
    body = Payload(zstandard.ZstdCompressor().compress(b"x" * 100_000))
    requests = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, headers={"content-encoding": "zstd"}, stream=body)

    async with DirectClient(SchemeGate(), transport=httpx.MockTransport(handle)) as client:
        with pytest.raises((httpx.DecodingError, ValueError), match=r"[Ee]ncoded"):
            await client.fetch("https://example.com/a.txt", timeout=2)
    assert not body.read
    assert requests[0].headers["accept-encoding"] == "identity"


class PublicGate(SchemeGate):
    def address_allowed(self, ip: str) -> bool:
        return ipaddress.ip_address(ip).is_global


class Peer:
    def __init__(self, address: str) -> None:
        self.address = address

    def get_extra_info(self, name: str) -> object:
        assert name == "server_addr"
        return self.address, 443


@pytest.mark.parametrize("private_hop", [0, 1])
async def test_item4_private_connected_peer_is_rejected_before_body_or_redirect(
    private_hop: int,
) -> None:
    calls = []
    body = Payload(b"private secret")

    def handle(request: httpx.Request) -> httpx.Response:
        hop = len(calls)
        calls.append(request)
        return httpx.Response(
            302 if hop == 0 else 200,
            headers={"location": "https://second.example/file.txt"} if hop == 0 else {},
            stream=body,
            extensions={"network_stream": Peer("127.0.0.1" if hop == private_hop else "1.1.1.1")},
        )

    async with DirectClient(PublicGate(), transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(PermissionError, match="private_address"):
            await client.fetch("https://example.com/file.txt", timeout=2)
    assert len(calls) == private_hop + 1
    assert not body.read


@pytest.mark.parametrize(
    "headers",
    [
        {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "2000000000"},
        {"RateLimit-Remaining": "0", "RateLimit-Reset": "120"},
        {"Retry-After": "60"},
    ],
)
def test_item22_api_rate_limits_preserve_reset_evidence(headers: dict[str, str]) -> None:
    verdict = detect(403, headers, "https://api.example.com/v1/data", "", "", "")
    assert verdict.status == "blocked"
    assert verdict.block is not None and verdict.block.kind == "rate_limited"
    assert next(reversed(headers.values())) in verdict.block.evidence
    assert "retry" in verdict.block.suggestion.lower()


def test_item22_nonexhausted_limit_headers_do_not_misclassify_forbidden() -> None:
    verdict = detect(
        403,
        {"x-ratelimit-remaining": "59", "x-ratelimit-reset": "2000000000"},
        "https://api.example.com/data",
        "",
        "",
        "",
    )
    assert verdict.block is not None and verdict.block.kind == "http_403"


async def test_item4_unknown_peer_fails_closed_with_restrictive_gate() -> None:
    async with DirectClient(
        PublicGate(), transport=httpx.MockTransport(lambda _: httpx.Response(200, text="secret"))
    ) as client:
        with pytest.raises(PermissionError, match="private_address"):
            await client.fetch("https://example.com/file.txt", timeout=2)
