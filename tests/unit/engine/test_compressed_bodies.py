"""A body sent gzip or deflate though hearth asked for identity is read under the same caps.

Measured 2026-11-30 on a local server that always compresses: the HTML page came back only
through Chrome, and the JSON endpoint and the CSV file failed with "Encoded HTTP responses
are refused" (docs/DESIGN.md section 5, Compressed bodies).
"""

import gzip
import json
import tracemalloc
import zlib
from collections.abc import AsyncIterator, Callable

import httpx
import pytest

from hearth.config import Settings
from hearth.engine import Engine
from hearth.models import Document, ScrapeOptions
from hearth.reading.focus import focused
from tests.support.engine_defaults import SchemeGate
from tests.unit.engine.test_http_first_router import ARTICLE, HOST, Site, trust

SETTINGS = Settings(http_first={"enabled": True})
READ = ScrapeOptions(fresh=True, fallback=False)
DATA = json.dumps({"service": "relay", "rows": [{"id": i, "load": i * 3} for i in range(30)]})
CSV = "station,month,rainfall_mm\n" + "".join(
    f"Harbor {i},2026-{1 + i % 9:02d},{40 + i}\n" for i in range(30)
)
BODIES = {
    "/guide": (ARTICLE, "text/html; charset=utf-8"),
    "/data.json": (DATA, "application/json"),
    "/rain.csv": (CSV, "text/csv"),
}


class Wire(httpx.AsyncByteStream):
    """A body as the network delivers it, in chunks; `content=` would be read up front."""

    def __init__(self, body: bytes) -> None:
        self.body = body

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for start in range(0, len(self.body), 16 * 1024):
            yield self.body[start : start + 16 * 1024]


def answer(body: bytes, media: str, encoding: str) -> httpx.Response:
    headers = {"content-type": media, "content-encoding": encoding}
    return httpx.Response(200, headers=headers, stream=Wire(body))


def compressed(body: bytes, form: str) -> bytes:
    if form == "gzip":
        return gzip.compress(body)
    if form == "deflate":
        return zlib.compress(body)
    raw = zlib.compressobj(wbits=-zlib.MAX_WBITS)  # deflate without its zlib wrapper
    return raw.compress(body) + raw.flush()


def server(form: str) -> Callable[[httpx.Request], httpx.Response]:
    encoding = "deflate" if form == "raw deflate" else form

    def serve(request: httpx.Request) -> httpx.Response:
        text, media = BODIES[request.url.path]
        return answer(compressed(text.encode(), form), media, encoding)

    return serve


@pytest.mark.parametrize(
    "form",
    [
        pytest.param("gzip", marks=pytest.mark.slow),
        "deflate",
        pytest.param("raw deflate", marks=pytest.mark.slow),
    ],
)
async def test_compressed_html_json_and_csv_are_read_over_plain_http(
    monkeypatch: pytest.MonkeyPatch, form: str
) -> None:
    site = Site(monkeypatch, server(form))
    async with Engine(SETTINGS, gate=SchemeGate(), passes=None) as engine:
        await trust(engine)
        page = await engine.scrape(HOST + "/guide", READ)
        data = await engine.scrape(HOST + "/data.json", READ)
        table = await engine.scrape(HOST + "/rain.csv", READ)
        with focused("Harbor 17 rainfall_mm", 2400):
            rows = await engine.scrape(HOST + "/rain.csv", READ)
    assert page.ok and page.meta["html_source"] == "http_first", page.error
    assert "promotes the standby" in page.markdown and site.renders == []
    assert data.ok and data.content_type == "json" and '"load": 87' in data.markdown
    assert table.ok and "Harbor 29,2026-03,69" in table.markdown
    assert rows.ok and "Harbor 17" in rows.markdown and "| 57 |" in rows.markdown, rows.markdown


def bomb(size: int) -> bytes:
    """`size` zero bytes, gzipped without ever holding them all."""
    packer = zlib.compressobj(wbits=16 + zlib.MAX_WBITS)
    block = bytes(1024 * 1024)
    return b"".join(packer.compress(block) for _ in range(size // len(block))) + packer.flush()


@pytest.mark.parametrize("path", ["/data.json", pytest.param("/rain.csv", marks=pytest.mark.slow)])
async def test_a_compressed_body_over_the_cap_is_refused_with_a_size_reply_unexpanded(
    monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    body = bomb(256 * 1024 * 1024)  # about 250 KB on the wire
    Site(monkeypatch, lambda _: answer(body, BODIES[path][1], "gzip"))
    async with Engine(SETTINGS, gate=SchemeGate(), passes=None) as engine:
        tracemalloc.start()
        try:
            doc = await engine.scrape(HOST + path, READ)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
    assert doc.status == "error" and doc.block is not None, doc
    assert doc.block.kind == "size_limit" and "exceeds size cap" in doc.block.evidence
    # The reader stopped at its 5 MiB cap; inflating the whole body would hold 256 MiB.
    assert peak < 48 * 1024 * 1024


@pytest.mark.parametrize(
    ("path", "kind"), [("/data.json", "refused"), ("/rain.csv", "table_encoding")]
)
async def test_an_encoding_without_a_bounded_decoder_is_refused_as_before(
    monkeypatch: pytest.MonkeyPatch, path: str, kind: str
) -> None:
    text, media = BODIES[path]
    Site(monkeypatch, lambda _: answer(text.encode(), media, "br"))
    async with Engine(SETTINGS, gate=SchemeGate(), passes=None) as engine:
        doc: Document = await engine.scrape(HOST + path, READ)
    assert doc.status == "error" and doc.block is not None and doc.block.kind == kind
    assert doc.block.evidence == "Encoded HTTP responses are refused"
