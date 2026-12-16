"""HTTP/2 through the actual TLS relay, including compressed caps and early close."""

import asyncio
import gzip
from contextlib import suppress

import pytest
import zstandard
from h2.config import H2Configuration
from h2.connection import H2Connection
from h2.events import RequestReceived

pytest.importorskip("curl_cffi")

from hearth.engine.impersonate.client import BrowserHTTPClient
from hearth.policy.gate import PolicyGate
from tests.support.auth_proxy import tls_fixture
from tests.unit.engine.test_browser_http_native import local_settings


@pytest.mark.parametrize("mode", ["gzip", "zstd", "br", "rate", "cancel", "trailers"])
async def test_h2_boundaries(tmp_path, mode):
    tls, cert = tls_fixture(tmp_path)
    tls.set_alpn_protocols(["h2"])
    started, disconnected = asyncio.Event(), asyncio.Event()
    hits = []

    async def origin(reader, writer):
        connection = H2Connection(H2Configuration(client_side=False, header_encoding="utf-8"))
        connection.initiate_connection()
        writer.write(connection.data_to_send())
        try:
            while chunk := await reader.read(65536):
                for event in connection.receive_data(chunk):
                    if not isinstance(event, RequestReceived):
                        continue
                    hits.append(dict(event.headers))
                    assert writer.get_extra_info("ssl_object").selected_alpn_protocol() == "h2"
                    headers = [
                        (":status", "429" if mode == "rate" else "200"),
                        ("content-type", "text/plain"),
                    ]
                    if mode == "rate":
                        headers.append(("retry-after", "0"))
                    if mode in {"gzip", "zstd", "br"}:
                        headers.append(("content-encoding", mode))
                    connection.send_headers(event.stream_id, headers)
                    if mode in {"gzip", "zstd", "br"}:
                        data = b"x" * 1000000
                        data = gzip.compress(data) if mode == "gzip" else zstandard.compress(data)
                        if mode == "br":
                            # Authored fixture: Brotli encoding of one million ASCII x bytes.
                            data = bytes.fromhex("5b3f428f5f022f1e0b04f2731e00")
                        connection.send_data(event.stream_id, data, end_stream=True)
                    elif mode == "trailers":
                        connection.send_data(event.stream_id, b"Requested content")
                        connection.send_headers(
                            event.stream_id,
                            [("retry-after", "999"), ("x-trailer", "ignored")],
                            end_stream=True,
                        )
                    started.set()
                writer.write(connection.data_to_send())
                await writer.drain()
        except ConnectionError:
            pass
        finally:
            disconnected.set()
            writer.close()
            with suppress(ConnectionError):
                await writer.wait_closed()

    async with await asyncio.start_server(origin, "127.0.0.1", 0, ssl=tls) as server:
        url = f"https://127.0.0.1:{server.sockets[0].getsockname()[1]}/file.txt"
        gate = PolicyGate(local_settings())
        async with BrowserHTTPClient(gate, verify=str(cert)) as client:
            if mode in {"gzip", "zstd", "br"}:
                with pytest.raises(ValueError, match="size cap"):
                    await client.fetch(url, timeout=3, max_bytes=8192)
            elif mode == "cancel":
                task = asyncio.create_task(client.fetch(url, timeout=3))
                await asyncio.wait_for(started.wait(), 10)
                assert "127.0.0.1" not in gate._pending_dispatch
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            else:
                raw = await asyncio.wait_for(client.fetch(url, timeout=3), 2)
                if mode == "rate":
                    assert raw.status == 429 and raw.headers["retry-after"] == "0"
                else:
                    assert raw.body == b"Requested content" and "retry-after" not in raw.headers
            await asyncio.wait_for(disconnected.wait(), 10)
        assert len(hits) == 1
        assert "proxy-authorization" not in hits[0] and "proxy-hearth-dispatch" not in hits[0]
