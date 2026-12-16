"""Sitemap discovery on synthetic sites: gzip, caps, text, path sitemaps, robots, big indexes."""

import asyncio
import gzip
import time
import tracemalloc
import zlib
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import httpx
import pytest
from mcp.types import CallToolResult

from hearth.config import PolicySettings, Settings
from hearth.crawl import site_reader, sitemaps
from hearth.crawl.site_map import map_report
from hearth.crawl.site_reader import SiteReader
from hearth.crawl.sitemap_parse import Gunzip, SitemapCut, SitemapRead, SitemapStream
from hearth.crawl.sitemaps import discover, scope_of, under
from hearth.crawl.sphinx_inventory import inventory_pages
from hearth.egress.http import BODY_RULES, BodyRules, BoundedTransport
from hearth.mcp import server as mcp_server
from hearth.models import MapReport
from hearth.output.render import render_map, save_map
from hearth.policy.gate import PolicyGate
from hearth.tools.requests import MapRequest
from tests.support.engine_defaults import SchemeGate
from tests.support.fake_engine import FakeEngine, page
from tests.support.reply_service import installed_replies

ROOT = "https://docs.example/"
Handler = Callable[[httpx.Request], httpx.Response]


def urlset(*paths: str) -> bytes:
    items = "".join(f"<url><loc>{ROOT}{p}</loc></url>" for p in paths)
    return f'<?xml version="1.0"?><urlset xmlns="x">{items}</urlset>'.encode()


def index(*children: str) -> bytes:
    items = "".join(f"<sitemap><loc>{ROOT}{c}</loc></sitemap>" for c in children)
    return f"<sitemapindex>{items}</sitemapindex>".encode()


def site(payloads: dict[str, bytes | str], seen: list[str] | None = None) -> SiteReader:
    def handle(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request.url.path)
        payload = payloads.get(request.url.path)
        return httpx.Response(404 if payload is None else 200, content=payload or b"")

    return reader_for(handle)


def reader_for(handle: Handler) -> SiteReader:
    gate = PolicyGate(
        Settings(
            policy_defaults=PolicySettings(
                allow_private_hosts=True, default_min_interval_s=0, default_jitter_s=0
            )
        )
    )
    return SiteReader(gate=gate, transport=httpx.MockTransport(handle))


async def found(io: SiteReader, root: str = ROOT) -> sitemaps.Discovery:
    try:
        return await discover(io, root)
    finally:
        await io.close()


async def test_gzip_transfer_encoding_is_accepted_for_sitemaps_only() -> None:
    accepted: dict[str, str] = {}

    def handle(request: httpx.Request) -> httpx.Response:
        accepted[request.url.path] = request.headers["Accept-Encoding"]
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="Sitemap: https://docs.example/s/en.xml.gz")
        if request.url.path == "/s/en.xml.gz":  # MDN: a .xml.gz served as Content-Encoding: gzip
            body = gzip.compress(urlset("en/a", "en/b"))
            return httpx.Response(200, headers={"Content-Encoding": "gzip"}, content=body)
        return httpx.Response(404)

    result = await found(reader_for(handle))
    assert result.urls == (ROOT + "en/a", ROOT + "en/b")
    assert accepted["/robots.txt"] == "identity" and accepted["/s/en.xml.gz"] == "gzip"


async def test_gzip_file_inside_gzip_transfer_and_other_encodings_refused() -> None:
    double = gzip.compress(gzip.compress(urlset("deep")))

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/sitemap.xml":
            return httpx.Response(200, headers={"Content-Encoding": "gzip"}, content=double)
        if request.url.path == "/sitemap_index.xml":
            return httpx.Response(200, headers={"Content-Encoding": "br"}, content=urlset("x"))
        return httpx.Response(404)

    assert (await found(reader_for(handle))).urls == (ROOT + "deep",)


def test_decompression_bomb_stops_at_the_cap() -> None:
    bomb = gzip.compress(b"\0" * (20 * 1024 * 1024))  # about 20 KB on the wire
    layer = Gunzip(max_bytes=4096)
    tracemalloc.start()
    try:
        with pytest.raises(SitemapCut) as cut:
            layer.feed(bomb)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert len(cut.value.args[1]) == 4096 and "decompressed size cap" in cut.value.args[0]
    assert peak < 1024 * 1024  # never inflated the 20 MB


def test_compressed_sitemap_cut_at_the_cap_keeps_what_was_read() -> None:
    body = gzip.compress(urlset(*(f"p{i}" for i in range(5000))))
    stream = SitemapStream(gzip_encoded=False, max_bytes=8192, max_urls=50_000)
    for start in range(0, len(body), 1000):
        if not stream.feed(body[start : start + 1000]):
            break
    read = stream.finish()
    assert read.cut and "size cap" in read.cut and read.bytes == 8192
    assert 50 < len(read.urls) < 5000 and read.urls[0] == ROOT + "p0"


async def test_oversized_sitemap_is_streamed_and_cut(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(site_reader, "SITEMAP_MAX_BYTES", 16 * 1024)
    body = urlset(*(f"page-{i}" for i in range(4000)))  # about 170 KB
    sent: list[int] = []

    class Chunks(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            for start in range(0, len(body), 4096):
                sent.append(start)
                yield body[start : start + 4096]

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/sitemap.xml":
            return httpx.Response(200, stream=Chunks())
        return httpx.Response(404)

    result = await found(reader_for(handle))
    assert 100 < len(result.urls) < 4000 and result.urls[0] == ROOT + "page-0"
    assert len(sent) <= 5  # stopped reading near 16 KB, never took all 170 KB
    assert any("sitemap.xml was cut at the transfer cap" in note for note in result.notes)


async def test_gzip_sitemap_stops_reading_the_wire_at_the_decompressed_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(site_reader, "SITEMAP_MAX_BYTES", 16 * 1024)
    body = gzip.compress(urlset(*(f"page-{i}" for i in range(20_000))))
    sent: list[int] = []

    class Chunks(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            for start in range(0, len(body), 1024):
                sent.append(start)
                yield body[start : start + 1024]

    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"Content-Encoding": "gzip"}, stream=Chunks())

    io = reader_for(handle)
    try:
        read = await io.read_sitemap(ROOT + "sitemap.xml", ROOT, seconds=5)
    finally:
        await io.close()
    assert read is not None and read.cut and "decompressed size cap" in read.cut
    assert 100 < len(read.urls) < 20_000 and len(sent) <= 4  # the wire cap is 16 chunks


async def test_slow_sitemap_is_cut_at_its_time_limit() -> None:
    class Slow(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield b"<urlset><url><loc>https://docs.example/first</loc></url>"
            await asyncio.sleep(30)
            yield b"</urlset>"

    io = reader_for(lambda _: httpx.Response(200, stream=Slow()))
    try:
        read = await io.read_sitemap(ROOT + "sitemap.xml", ROOT, seconds=0.3)
    finally:
        await io.close()
    assert read is not None and read.urls == (ROOT + "first",)
    assert read.cut == "the time limit for one sitemap"


async def test_text_sitemap_from_robots_line_in_any_case() -> None:
    io = site(
        {
            "/robots.txt": "User-agent: *\n  SITEMAP:  https://docs.example/sitemap.txt \n",
            "/sitemap.txt": "https://docs.example/stable/\nnot a url\n\nhttps://docs.example/beta/",
        }
    )
    result = await found(io)
    assert result.urls == (ROOT + "stable/", ROOT + "beta/")


async def test_path_sitemap_is_tried_only_when_the_root_lists_nothing_there() -> None:
    seen: list[str] = []
    io = site({"/uv/sitemap.xml": urlset("uv/", "uv/guide/")}, seen)
    result = await found(io, ROOT + "uv/")
    assert result.urls == (ROOT + "uv/", ROOT + "uv/guide/")
    assert seen == ["/robots.txt", "/sitemap.xml", "/sitemap_index.xml", "/uv/sitemap.xml"]

    seen.clear()
    io = site({"/sitemap.xml": urlset("uv/", "uv/guide/")}, seen)
    assert (await found(io, ROOT + "uv/")).urls == (ROOT + "uv/", ROOT + "uv/guide/")
    assert "/uv/sitemap.xml" not in seen


async def test_large_index_reads_the_matching_child_first_and_stops_at_the_file_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sitemaps, "MAX_FILES", 6)
    children = [f"sitemap/blog-{i}.xml" for i in range(40)] + ["docs/latest/sitemap.xml"]
    payloads: dict[str, bytes | str] = {"/sitemap.xml": index(*children)}
    payloads |= {f"/{child}": urlset(f"blog/{i}") for i, child in enumerate(children[:-1])}
    payloads["/docs/latest/sitemap.xml"] = urlset("docs/latest/get-started/")
    seen: list[str] = []
    result = await found(site(payloads, seen), ROOT + "docs/latest/")
    assert result.urls[0] == ROOT + "docs/latest/get-started/"
    # Robots, the index, then the docs child in the first concurrent batch. Which of the
    # batch reaches the host first depends on thread scheduling (it differs on 3.13.13).
    assert "/docs/latest/sitemap.xml" in seen[2 : 2 + sitemaps.CONCURRENCY]
    assert len([path for path in seen if path != "/robots.txt"]) == 6
    assert any("sitemaps were not read: the cap of 6 sitemap files" in n for n in result.notes)


async def test_unsafe_declaration_split_across_chunks_is_refused() -> None:
    stream = SitemapStream(gzip_encoded=False, max_bytes=1 << 20, max_urls=10)
    stream.feed(b'<?xml version="1.0"?><!DOC')
    stream.feed(b"TYPE urlset><urlset><url><loc>https://docs.example/a</loc>")
    read = stream.finish()
    assert read.kind == "none" and read.urls == ()


def test_image_locs_and_url_cap() -> None:
    stream = SitemapStream(gzip_encoded=False, max_bytes=1 << 20, max_urls=2)
    stream.feed(
        b'<urlset xmlns:image="i"><url><loc>https://docs.example/a</loc>'
        b"<image:image><image:loc>https://docs.example/a.png</image:loc></image:image></url>"
        b"<url><loc>https://docs.example/b</loc></url><url><loc>https://docs.example/c</loc>"
        b"</url></urlset>"
    )
    read = stream.finish()
    assert read.urls == (ROOT + "a", ROOT + "b") and read.cut and "2 URLs" in read.cut


def inventory(*docs: str) -> bytes:
    lines = "".join(f"{doc} std:doc -1 {doc}.html Title of {doc}\n" for doc in docs)
    lines += "os.path py:module 0 library/os.path.html#module-$ -\n"
    head = b"# Sphinx inventory version 2\n# Project: X\n# Version: 3\n"
    return (
        head
        + b"# The remainder of this file is compressed using zlib.\n"
        + zlib.compress(lines.encode())
    )


async def test_sphinx_inventory_when_the_sitemap_lists_only_version_homes() -> None:
    io = site(
        {
            "/sitemap.xml": urlset("3/", "3.12/", "3.11/"),
            "/3/objects.inv": inventory("tutorial/index", "library/os"),
        }
    )
    result = await found(io, ROOT + "3/")
    assert result.urls[-2:] == (ROOT + "3/tutorial/index.html", ROOT + "3/library/os.html")
    assert ROOT + "3/library/os.path.html" not in result.urls  # objects are not pages
    assert any("Sphinx inventory" in note for note in result.notes)


async def test_nothing_under_the_path_says_where_urls_came_from() -> None:
    result = await found(site({"/sitemap.txt": "x"}), ROOT + "std/")
    assert result.urls == ()
    assert any("No sitemap lists pages under /std/" in note for note in result.notes)


async def test_map_lists_the_asked_path_first_and_counts_it() -> None:
    engine = FakeEngine({ROOT + "en/docs/": page(ROOT + "en/docs/", links=(ROOT + "about",))})
    io = site({"/sitemap.xml": urlset("en/blog/1", "en/docs/a", "en/docs/b")})
    try:
        report = await map_report(engine, ROOT + "en/docs/", None, 2, reader=io)
    finally:
        await io.close()
    assert report.urls == (ROOT + "en/docs/a", ROOT + "en/docs/b")
    assert (report.total, report.in_scope, report.scope) == (4, 2, "/en/docs/")
    text = render_map(report.urls, report=report)
    assert text.startswith("4 URLs, 2 under /en/docs/ (listed first); the first 2 are listed")


def test_large_map_is_saved_to_a_named_file() -> None:
    urls = [f"{ROOT}guide/{i}" for i in range(150)]
    saved = save_map(urls, ROOT)
    assert Path(saved).read_text(encoding="utf-8").split() == urls and "map-docs.example-" in saved
    assert f"all saved to {saved}" in render_map(urls, saved)


@pytest.mark.parametrize(
    ("url", "scope"),
    [(ROOT + "3/index.html", "/3/"), (ROOT + "terraform/docs", "/terraform/docs"), (ROOT, "/")],
)
def test_scope_of(url: str, scope: str) -> None:
    assert scope_of(url) == scope


def test_under_respects_path_segments() -> None:
    assert under(ROOT + "terraform/docs", "/terraform/docs")
    assert under(ROOT + "terraform/docs/cli", "/terraform/docs")
    assert not under(ROOT + "terraform/docsy", "/terraform/docs")
    assert under(ROOT + "3/library/os.html", "/3/") and not under(ROOT + "3.12/", "/3/")


async def test_body_rules_extension_does_not_leave_the_process() -> None:
    forwarded: list[dict[str, object]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        forwarded.append(dict(request.extensions))
        return httpx.Response(200, content=b"ok")

    async with httpx.AsyncClient(transport=BoundedTransport(httpx.MockTransport(handle))) as c:
        response = await c.get(ROOT, extensions={BODY_RULES: BodyRules(10, gzip=True)})
    assert response.content == b"ok" and BODY_RULES not in forwarded[0]


class TimedReader(SiteReader):
    """Sitemaps answered in-process with set delays, without host pacing in the way."""

    def __init__(self, delays: dict[str, float]) -> None:
        super().__init__(
            gate=SchemeGate(), transport=httpx.MockTransport(lambda _: httpx.Response(404))
        )
        self.delays, self.active, self.peak = delays, 0, 0

    async def read_sitemap(self, url: str, root: str, *, seconds: float) -> SitemapRead | None:
        path = url.removeprefix(ROOT)
        if path == "sitemap.xml":
            return SitemapRead("index", tuple(ROOT + name for name in self.delays))
        if path not in self.delays:
            return None
        self.active += 1
        self.peak = max(self.peak, self.active)
        await asyncio.sleep(self.delays[path])
        self.active -= 1
        return SitemapRead("urlset", (ROOT + path.removesuffix(".xml"),))


async def test_sitemaps_are_read_two_at_a_time_and_kept_in_start_order() -> None:
    io = TimedReader({"slow.xml": 0.3, "fast.xml": 0.01, "third.xml": 0.01})
    result = await found(io)
    assert result.urls == (ROOT + "slow", ROOT + "fast", ROOT + "third")
    assert io.peak == 2


async def test_mcp_map_names_the_file_with_every_url(monkeypatch: pytest.MonkeyPatch) -> None:
    urls = tuple(f"{ROOT}docs/{i}" for i in range(120))
    report = MapReport(
        urls=urls, total=300, scope="/docs/", in_scope=120, notes=("x.xml was cut at a cap.",)
    )

    async def map_report(request: MapRequest) -> MapReport:
        assert request.url == ROOT + "docs/"
        return report

    installed_replies(monkeypatch, site_map_report=map_report)
    result = await mcp_server.server.call_tool("map", {"url": ROOT + "docs/"})
    assert isinstance(result, CallToolResult) and not result.is_error
    text = "\n".join(item.text for item in result.content if item.type == "text")
    saved = text.split("saved to ", 1)[1].split("\n", 1)[0]
    assert text.startswith("300 URLs, 120 under /docs/ (listed first); the first 120 are listed")
    listed = (await asyncio.to_thread(Path(saved).read_text)).split()
    assert listed == list(urls) and "- x.xml was cut at a cap." in text
    assert f"{ROOT}docs/49" in text and f"{ROOT}docs/50" not in text  # a sample, not the list


async def test_a_plain_text_error_page_is_not_a_sitemap() -> None:
    seen: list[str] = []
    io = site({"/sitemap.xml": "Not found", "/sitemap_index.xml": urlset("a")}, seen)
    assert (await found(io)).urls == (ROOT + "a",)
    assert seen[-1] == "/sitemap_index.xml"


async def test_a_read_waiting_past_its_limit_is_given_up(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sitemaps, "SITEMAP_SECONDS", 0.05)
    monkeypatch.setattr(sitemaps, "WAIT_MARGIN", 0.05)
    io = TimedReader({"held.xml": 30.0, "next.xml": 0.0})
    started = asyncio.get_running_loop().time()
    result = await found(io)
    assert result.urls == (ROOT + "next",)
    assert asyncio.get_running_loop().time() - started < 2


async def test_a_redirect_inside_the_asked_path_keeps_it_as_the_scope() -> None:
    asked, final = ROOT + "docs/", ROOT + "docs/intro/overview/"
    start = page(asked, links=(ROOT + "docs/guide/",)).model_copy(update={"final_url": final})
    seen: list[str] = []
    io = site({"/sitemap.xml": urlset("docs/intro/overview/", "docs/api/", "blog/")}, seen)
    try:
        report = await map_report(FakeEngine({asked: start}), asked, reader=io)
    finally:
        await io.close()
    assert (report.scope, report.in_scope) == ("/docs/", 3)
    assert seen == ["/robots.txt", "/sitemap.xml"]  # no probes under the leaf page


async def test_a_named_sitemap_that_fails_is_reported() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="Sitemap: https://docs.example/server-sitemap.xml")
        if request.url.path == "/server-sitemap.xml":
            return httpx.Response(503)
        if request.url.path == "/sitemap.xml":
            return httpx.Response(200, content=urlset("a"))
        return httpx.Response(404)

    result = await found(reader_for(handle))
    assert result.urls == (ROOT + "a",)
    assert result.notes == ("https://docs.example/server-sitemap.xml could not be read: HTTP 503.",)


def _entity_sitemap(levels: int = 1) -> str:
    """A urlset whose `<loc>` is an internal entity, nested `levels` deep (x10 per level)."""
    entities = ['<!ENTITY e0 "https://docs.example/aaaaaaaaaa">']
    entities += [f'<!ENTITY e{n} "{f"&e{n - 1};" * 10}">' for n in range(1, levels + 1)]
    return (
        f"<?xml version='1.0'?><!DOCTYPE urlset [{''.join(entities)}]>"
        f"<urlset><url><loc>&e{levels};</loc></url></urlset>"
    )


def _utf16(text: str, codec: str) -> bytes:
    """BOM-less UTF-16 as a generator can emit it (the codec adds a BOM only for `utf-16`)."""
    return text.encode(codec)


@pytest.mark.parametrize("codec", ["utf-8", "utf-16-le", "utf-16-be", "utf-16"])
def test_entities_are_refused_in_every_encoding_and_reported(codec: str) -> None:
    """A guard that scans for ASCII `<!ENTITY` never sees it in UTF-16 (706 bytes became 1 MB)."""
    stream = SitemapStream(gzip_encoded=False, max_bytes=1 << 20, max_urls=10)
    stream.feed(_utf16(_entity_sitemap(5), codec))
    read = stream.finish()
    assert read.urls == () and read.kind == "none"
    assert read.cut is not None and "DTD or entities" in read.cut  # not an empty sitemap


def test_an_ebcdic_document_is_not_read_as_a_sitemap() -> None:
    stream = SitemapStream(gzip_encoded=False, max_bytes=1 << 20, max_urls=10)
    stream.feed(
        _entity_sitemap(1)
        .replace("version='1.0'", "version='1.0' encoding='cp037'")
        .encode("cp037")
    )
    read = stream.finish()
    assert read.urls == () and read.kind == "none"


@pytest.mark.parametrize(
    "encoding", ["windows-1252", "iso-8859-15", "iso-8859-2", "shift_jis", "euc-jp", "utf-8"]
)
def test_sitemaps_in_other_encodings_still_return_their_urls(encoding: str) -> None:
    """ASCII URLs with a foreign declaration and non-ASCII text elsewhere in the file."""
    text = (
        f"<?xml version='1.0' encoding='{encoding}'?><urlset><url><loc>{ROOT}a</loc>"
        f"<changefreq>weekly</changefreq></url><!-- caf\u00e9 -->"
        f"<url><loc>{ROOT}b</loc></url></urlset>"
    )
    codec = "latin-1" if encoding.startswith(("iso", "windows")) else encoding
    try:
        data = text.encode(codec)
    except UnicodeEncodeError:  # the accent has no mapping in this codec: keep the ASCII file
        data = text.replace("\u00e9", "e").encode(codec)
    stream = SitemapStream(gzip_encoded=False, max_bytes=1 << 20, max_urls=10)
    stream.feed(data)
    assert stream.finish().urls == (ROOT + "a", ROOT + "b")


def test_utf16_sitemap_with_a_byte_order_mark_without_a_dtd_reads() -> None:
    body = urlset("a").decode().replace('<?xml version="1.0"?>', "")
    stream = SitemapStream(gzip_encoded=False, max_bytes=1 << 20, max_urls=10)
    stream.feed(body.encode("utf-16"))
    assert stream.finish().urls == (ROOT + "a",)


@pytest.mark.parametrize(
    "prefix",
    [b"", b"\xef\xbb\xbf", b"  \n"],
    ids=["plain", "utf8-bom", "leading-space"],
)
@pytest.mark.parametrize(
    "declaration",
    [
        b"",
        b"<?xml version='1.0' encoding='UTF-8'?>",
        b"<?xml version='1.0' encoding='iso-8859-1'?>",
    ],
    ids=["none", "utf-8", "latin-1"],
)
def test_ordinary_sitemaps_still_read_in_split_chunks(prefix: bytes, declaration: bytes) -> None:
    body = prefix + declaration + b"<urlset><url><loc>" + (ROOT + "a").encode() + b"</loc></url>"
    body += b"<url><loc>" + (ROOT + "b").encode() + b"</loc></url></urlset>"
    stream = SitemapStream(gzip_encoded=False, max_bytes=1 << 20, max_urls=10)
    for start in range(0, len(body), 7):  # the declaration arrives split across chunks
        stream.feed(body[start : start + 7])
    assert stream.finish().urls == (ROOT + "a", ROOT + "b")


def test_gzip_sitemap_with_latin1_declaration_reads() -> None:
    inner = b"<urlset><url><loc>" + (ROOT + "a").encode() + b"</loc></url></urlset>"
    body = gzip.compress(b"<?xml version='1.0' encoding='ISO-8859-1'?>" + inner)
    stream = SitemapStream(gzip_encoded=False, max_bytes=1 << 20, max_urls=10)
    stream.feed(body)
    assert stream.finish().urls == (ROOT + "a",)


def test_sphinx_inventory_whitespace_lines_are_read_in_linear_time() -> None:
    """200 whitespace lines (1.2 KB compressed) took 13.7 s: the line pattern was quadratic."""
    head = b"# Sphinx inventory version 2\n# Project: X\n# Version: 3\n# The remainder is zlib\n"
    lines = ("a" + " " * 4000 + "x\n") * 200 + "intro std:doc -1 intro.html -\n"
    body = head + zlib.compress(lines.encode())
    started = time.perf_counter()
    pages, _ = inventory_pages(body, "https://docs.example/3/", max_bytes=1 << 24, max_urls=100)
    assert time.perf_counter() - started < 1.0
    assert pages == ("https://docs.example/3/intro.html",)


@pytest.mark.parametrize(
    ("line", "page"),
    [
        ("tutorial/index std:doc -1 tutorial/index.html -", "tutorial/index.html"),
        ("tutorial/index std:doc -1 tutorial/index.html Tutorial title", "tutorial/index.html"),
        ("api std:doc 1 api.html#top API", "api.html"),
        ("guide std:doc -1 $ Guide", "guide"),
        ("Some label std:label -1 x.html#l Some label", None),
        ("a std:doc notanumber b.html -", None),
    ],
)
def test_sphinx_inventory_lines_keep_their_matches(line: str, page: str | None) -> None:
    head = b"# Sphinx inventory version 2\n# Project: X\n# Version: 3\n# The remainder is zlib\n"
    pages, _ = inventory_pages(
        head + zlib.compress(line.encode()), "https://d.example/", max_bytes=1 << 20, max_urls=9
    )
    assert pages == ((f"https://d.example/{page}",) if page else ())
