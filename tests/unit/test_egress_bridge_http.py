"""Proxy parsing must preserve target identity and reject ambiguous framing."""

import pytest

from hearth.egress.bridge_http import MAX_BODY, parse_request


@pytest.mark.parametrize(
    "headers",
    [
        b"Content-Length: 1\r\nContent-Length: 1\r\n",
        b"Content-Length: -1\r\n",
        b"Transfer-Encoding: chunked\r\n",
        b"Host: one.example\r\nHost: other.example\r\n",
        b"Content-Length: 1\r\nConnection: content-length\r\n",
        b"X-Header: one\r\n continuation\r\n",
        f"Content-Length: {MAX_BODY + 1}\r\n".encode(),
    ],
)
def test_ambiguous_or_unbounded_request_is_refused(headers: bytes) -> None:
    with pytest.raises(ValueError):
        parse_request(b"POST http://example.com/ HTTP/1.1\r\n" + headers + b"\r\n")


@pytest.mark.parametrize(
    "authority", ["example.com", "example.com:0", "example.com:443#x", "example.com:443?x"]
)
def test_connect_requires_exact_host_and_port(authority: str) -> None:
    with pytest.raises(ValueError):
        parse_request(f"CONNECT {authority} HTTP/1.1\r\n\r\n".encode())
