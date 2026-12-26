"""Native callbacks bound decoded data and preserve terminal response headers."""

import pytest

from hearth.engine.impersonate.body import HeaderBody, HeadersComplete


def feed_headers(body, status=200, **headers):
    body.header(f"HTTP/2 {status}\r\n".encode())
    for key, value in headers.items():
        body.header(f"{key.replace('_', '-')}: {value}\r\n".encode())
    body.header(b"\r\n")


def test_callback_caps_decoded_content_before_adding_chunk():
    body = HeaderBody(max_bytes=8)
    feed_headers(body, content_type="text/plain")
    body.content(b"abc")
    with pytest.raises(ValueError, match="size cap"):
        body.content(b"123456")
    assert bytes(body.body) == b"abc"


def test_headers_are_bounded_across_interim_blocks():
    body = HeaderBody()
    body.header(b"HTTP/1.1 103 Early Hints\r\n")
    body.header(b"Link: <https://example.com/file>\r\n")
    body.header(b"\r\n")
    feed_headers(body, content_type="application/pdf")
    assert body.status == 200 and "link" not in body.headers
    with pytest.raises(ValueError, match="headers"):
        body.header(b"x:" + b"x" * 65536)


@pytest.mark.parametrize("headers", [{"retry_after": "0"}, {"location": "/next.pdf"}])
def test_terminal_headers_stop_before_body(headers):
    body = HeaderBody()
    with pytest.raises(HeadersComplete):
        feed_headers(body, 302 if "location" in headers else 429, **headers)
    assert bytes(body.body) == b""
    assert body.headers[next(iter(headers)).replace("_", "-")] == next(iter(headers.values()))


def test_content_length_does_not_override_decoded_size_cap():
    body = HeaderBody(max_bytes=5)
    feed_headers(body, content_encoding="gzip", content_length="2")
    with pytest.raises(ValueError, match="size cap"):
        body.content(b"decoded beyond limit")
