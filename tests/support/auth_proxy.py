"""Owned HTTP/SOCKS5 proxies: synthetic auth and explicitly allowed loopback targets only."""

from __future__ import annotations

import asyncio
import base64
import ipaddress
import ssl
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

USERNAME = "synthetic-proxy-user"
PASSWORD = "synthetic-proxy-password"


class AuthProxy:
    def __init__(
        self,
        kind: Literal["http", "https", "socks5"],
        allowed_ports: tuple[int, ...],
        *,
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        self.kind, self.allowed_ports = kind, allowed_ports
        self.ssl_context = ssl_context
        self.url = ""
        self.targets: tuple[tuple[str, int], ...] = ()
        self.auth_attempts = 0
        self.reject_auth = False
        self._server: asyncio.Server | None = None
        self._tasks: set[asyncio.Task[None]] = set()

    async def __aenter__(self) -> AuthProxy:
        self._server = await asyncio.start_server(
            self._accept, "127.0.0.1", 0, ssl=self.ssl_context, limit=32768
        )
        port = self._server.sockets[0].getsockname()[1]
        self.url = f"{self.kind}://127.0.0.1:{port}"
        return self

    async def __aexit__(self, *exc: object) -> None:
        assert self._server is not None
        self._server.close()
        await self._server.wait_closed()
        for task in tuple(self._tasks):
            task.cancel()
        await asyncio.gather(*tuple(self._tasks), return_exceptions=True)

    def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.create_task(self._serve(reader, writer))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        upstream: asyncio.StreamWriter | None = None
        try:
            target = await (
                self._socks(reader, writer) if self.kind == "socks5" else self._http(reader, writer)
            )
            if target is None:
                return
            host, port = target
            if not ipaddress.ip_address(host).is_loopback or port not in self.allowed_ports:
                return
            self.targets = (*self.targets, target)
            remote, upstream = await asyncio.open_connection(host, port)
            writer.write(
                b"\x05\x00\x00\x01\x7f\x00\x00\x01\x00\x00"
                if self.kind == "socks5"
                else b"HTTP/1.1 200 Connection established\r\n\r\n"
            )
            await writer.drain()
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(self._copy(reader, upstream))
                tasks.create_task(self._copy(remote, writer))
        except (OSError, ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            pass
        finally:
            for stream in (writer, upstream):
                if stream:
                    stream.close()
                    with suppress(OSError):
                        await stream.wait_closed()

    async def _http(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> tuple[str, int] | None:
        head = (await reader.readuntil(b"\r\n\r\n")).decode("ascii")
        line, *headers = head.split("\r\n")
        self.auth_attempts += 1
        credential = base64.b64encode(f"{USERNAME}:{PASSWORD}".encode()).decode()
        if self.reject_auth or f"Proxy-Authorization: Basic {credential}" not in headers:
            writer.write(b"HTTP/1.1 407 Proxy Authentication Required\r\nContent-Length: 0\r\n\r\n")
            await writer.drain()
            return None
        method, authority, version = line.split(" ")
        assert method == "CONNECT" and version == "HTTP/1.1"
        host, port = authority.rsplit(":", 1)
        return host.strip("[]"), int(port)

    async def _socks(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> tuple[str, int] | None:
        version, count = await reader.readexactly(2)
        assert version == 5 and 2 in await reader.readexactly(count)
        writer.write(b"\x05\x02")
        await writer.drain()
        version, length = await reader.readexactly(2)
        assert version == 1
        username = await reader.readexactly(length)
        length = (await reader.readexactly(1))[0]
        password = await reader.readexactly(length)
        self.auth_attempts += 1
        accepted = (
            not self.reject_auth and username == USERNAME.encode() and password == PASSWORD.encode()
        )
        writer.write(b"\x01\x00" if accepted else b"\x01\x01")
        await writer.drain()
        if not accepted:
            return None
        version, command, reserved, kind = await reader.readexactly(4)
        assert (version, command, reserved) == (5, 1, 0) and kind in (1, 4)
        host = str(ipaddress.ip_address(await reader.readexactly(4 if kind == 1 else 16)))
        port = int.from_bytes(await reader.readexactly(2), "big")
        return host, port

    @staticmethod
    async def _copy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
        if writer.can_write_eof():
            writer.write_eof()
        else:
            writer.close()


def tls_fixture(
    directory: Path, *, hosts: tuple[str, ...] = ("localhost", "127.0.0.1")
) -> tuple[ssl.SSLContext, Path]:
    """Generate a short-lived synthetic CA/server certificate, never disabling verification."""
    key, certificate = directory / "key.pem", directory / "certificate.pem"
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hosts[0])])
    names: list[x509.GeneralName] = []
    for host in hosts:
        try:
            names.append(x509.IPAddress(ipaddress.ip_address(host)))
        except ValueError:
            names.append(x509.DNSName(host))
    usage = x509.KeyUsage(
        digital_signature=True,
        key_encipherment=True,
        key_cert_sign=True,
        content_commitment=False,
        data_encipherment=False,
        key_agreement=False,
        crl_sign=False,
        encipher_only=False,
        decipher_only=False,
    )
    now = datetime.now(UTC)
    signed = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(private.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName(names), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(usage, critical=True)
        .sign(private, hashes.SHA256())
    )
    key.write_bytes(
        private.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    certificate.write_bytes(signed.public_bytes(serialization.Encoding.PEM))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certificate, key)
    return context, certificate
