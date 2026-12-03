"""Strict, bounded parsing for the bridge's single HTTP request boundary."""

import asyncio
import base64
import hmac
import ipaddress
import re
from dataclasses import dataclass
from urllib.parse import urlsplit, urlunsplit

from hearth.egress.dispatch import DISPATCH_HEADER
from hearth.policy.gate import normalize_url

MAX_HEADERS = 32768
MAX_BODY = 8 * 1024 * 1024
_TOKEN = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")


@dataclass(frozen=True)
class ProxyRequest:
    method: str
    url: str
    headers: tuple[tuple[str, str], ...]
    body_length: int

    def authenticated(self, username: str, password: str) -> bool:
        return _authenticated(self.headers, username, password)

    def origin_head(self) -> bytes:
        parsed = urlsplit(self.url)
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        excluded = {"proxy-authorization", "proxy-connection", "connection", "keep-alive", "host"}
        excluded.add(DISPATCH_HEADER.lower())
        for key, value in self.headers:
            if key.lower() == "connection":
                excluded.update(part.strip().lower() for part in value.split(","))
        headers = [(key, value) for key, value in self.headers if key.lower() not in excluded]
        headers.extend((("Host", parsed.netloc), ("Connection", "close")))
        lines = [f"{self.method} {path} HTTP/1.1", *(f"{key}: {value}" for key, value in headers)]
        return ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1")


def _authenticated(headers: tuple[tuple[str, str], ...], username: str, password: str) -> bool:
    values = [value for key, value in headers if key.lower() == "proxy-authorization"]
    expected = b"Basic " + base64.b64encode(f"{username}:{password}".encode())
    return len(values) == 1 and hmac.compare_digest(values[0].encode("latin-1"), expected)


def authenticated_head(head: bytes, username: str, password: str) -> bool:
    try:
        headers = tuple(_header(line) for line in head[:-4].decode("latin-1").split("\r\n")[1:])
    except ValueError:
        return False
    return _authenticated(headers, username, password)


async def read_head(reader: asyncio.StreamReader) -> bytes:
    head = await reader.readuntil(b"\r\n\r\n")
    if len(head) > MAX_HEADERS:
        raise ValueError("Proxy header limit exceeded")
    return head


def parse_request(head: bytes) -> ProxyRequest:
    if len(head) > MAX_HEADERS or not head.endswith(b"\r\n\r\n"):
        raise ValueError("Invalid proxy request boundary")
    lines = head[:-4].decode("latin-1").split("\r\n")
    method, target, version = lines[0].split(" ")
    if not _TOKEN.fullmatch(method) or version not in {"HTTP/1.0", "HTTP/1.1"}:
        raise ValueError("Invalid proxy request line")
    headers = tuple(_header(line) for line in lines[1:])
    length = _body_length(headers)
    if method == "CONNECT":
        authority = "https://" + _ipv6_authority(target)
        parsed = urlsplit(authority)
        if not parsed.port or any(char in target for char in "/?#") or length:
            raise ValueError("Invalid CONNECT authority")
        url = normalize_url(authority)
    else:
        original = urlsplit(target)
        target = urlunsplit(original._replace(netloc=_ipv6_authority(original.netloc)))
        normalize_url(target)  # Validate without rewriting the origin's path or query.
        url = target
        parsed = urlsplit(url)
        if parsed.scheme != "http" or parsed.fragment or parsed.port == 0:
            raise ValueError("Only plaintext absolute HTTP requests are accepted")
    return ProxyRequest(method, url, headers, length)


def _ipv6_authority(authority: str) -> str:
    if authority.startswith("[") or authority.count(":") < 2:
        return authority
    # HTTPcore serializes IPv6 proxy targets without brackets; require a literal and explicit port.
    host, _, port = authority.rpartition(":")
    address = ipaddress.IPv6Address(host)
    if not port.isascii() or not port.isdecimal() or not 0 < int(port) <= 65535:
        raise ValueError("Invalid proxy port")
    return f"[{address}]:{port}"


def _header(line: str) -> tuple[str, str]:
    name, separator, value = line.partition(":")
    if (
        not separator
        or not _TOKEN.fullmatch(name)
        or any((ord(char) < 32 and char != "\t") or ord(char) == 127 for char in value)
    ):
        raise ValueError("Invalid proxy header")
    return name, value.strip()


def _body_length(headers: tuple[tuple[str, str], ...]) -> int:
    if sum(name.lower() == "host" for name, _ in headers) > 1:
        raise ValueError("Ambiguous proxy Host header")
    for name, value in headers:
        if name.lower() == "connection" and {part.strip().lower() for part in value.split(",")} & {
            "host",
            "content-length",
            "transfer-encoding",
        }:
            raise ValueError("Connection header cannot remove request framing")
    lengths = [value for name, value in headers if name.lower() == "content-length"]
    if len(lengths) > 1 or any(
        name.lower() in {"transfer-encoding", "upgrade"} for name, _ in headers
    ):
        raise ValueError("Ambiguous or unsupported proxy body framing")
    if lengths and not re.fullmatch(r"[0-9]{1,10}", lengths[0]):
        raise ValueError("Invalid proxy content length")
    length = int(lengths[0]) if lengths else 0
    if length > MAX_BODY:
        raise ValueError("Proxy request body limit exceeded")
    return length


async def respond(writer: asyncio.StreamWriter, status: int) -> None:
    reason = {
        200: "Connection established",
        407: "Proxy Authentication Required",
        502: "Bad Gateway",
    }[status]
    extra = 'Proxy-Authenticate: Basic realm="hearth"\r\n' if status == 407 else ""
    close = "" if status == 200 else "Content-Length: 0\r\nConnection: close\r\n"
    writer.write(f"HTTP/1.1 {status} {reason}\r\n{extra}{close}\r\n".encode())
    await writer.drain()
