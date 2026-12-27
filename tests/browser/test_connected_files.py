"""Files that only the person's signed-in Chrome gets, read without a download or a copy."""

import asyncio
import contextlib
import gzip
import io
import sys
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import ClassVar
from uuid import uuid4

import openpyxl
import pytest
from tests.browser.test_connected_any_site import profile as profile  # noqa: PLC0414
from tests.browser.test_connected_read import browser_driver, cli_read, wait_connected
from tests.support.connected_update import stop_fixture_daemon
from tests.support.loopback_site import serve_loopback
from tests.support.platform import needs_connected_browser
from tests.support.slow_file import padded_pdf

from hearth.config.daemon_paths import paths
from hearth.connected_browser.files import UNCONFIRMED
from hearth.connected_browser.install import install
from hearth.daemon.lifecycle import ensure_running

pytestmark = [pytest.mark.browser, pytest.mark.connected, needs_connected_browser]
NAME = f"hearth-fixture-{uuid4().hex}"
MARK = "PRIVATEmarker"


def _workbook() -> bytes:
    book = openpyxl.Workbook()
    book.active.append(["Lamp", MARK])
    book.active.append(["Harbour", 42])
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


_CSV = f"lamp,{MARK}\nharbour,42\nmarket,7\n".encode()
FILES: dict[str, tuple[int, dict[str, str], bytes]] = {
    "/report": (200, {"Content-Type": "application/pdf"}, padded_pdf(3, MARK)),
    # Larger than one native message, so it can only arrive in parts.
    "/large": (200, {"Content-Type": "application/pdf"}, padded_pdf(20, MARK, 1_000_000)),
    "/table": (
        200,
        {
            "Content-Type": "text/csv",
            "Content-Disposition": f'attachment; filename="{NAME}.csv"',
            "Content-Encoding": "gzip",
        },
        gzip.compress(_CSV),
    ),
    "/book": (
        200,
        {
            "Content-Type": "application/octet-stream",
            "Content-Disposition": f'attachment; filename="{NAME}.xlsx"',
        },
        _workbook(),
    ),
    "/data": (200, {"Content-Type": "application/json"}, b'{"lamp": "%s"}' % MARK.encode()),
    "/archive": (
        200,
        {
            "Content-Type": "application/zip",
            "Content-Disposition": f'attachment; filename="{NAME}.zip"',
        },
        b"PK\x03\x04" + MARK.encode(),
    ),
    # Its connection ends 1,000 bytes early.
    "/dropped": (200, {"Content-Type": "application/pdf"}, padded_pdf(3, MARK)),
    "/denied": (403, {"Content-Type": "application/json"}, b'{"detail": "Not for this account"}'),
    "/gone": (404, {"Content-Type": "image/png"}, b""),
}


# Connections that end before the file does, by how the site gives its length: not at all (parts
# of their own size), as the packed size, and packed with no size.
_ROWS = b"".join(b"%d,%s\n" % (row, MARK.encode()) for row in range(20_000))
_PACKED = gzip.compress(_ROWS)
_CUT = {
    "/cut-parts": ({"Transfer-Encoding": "chunked"}, b"%x\r\n%s\r\n" % (len(_ROWS), _ROWS)),
    "/cut-packed": (
        {"Content-Encoding": "gzip", "Content-Length": str(len(_PACKED))},
        _PACKED[: len(_PACKED) // 2],
    ),
    "/cut-packed-parts": (
        {"Content-Encoding": "gzip", "Transfer-Encoding": "chunked"},
        b"%x\r\n%s\r\n" % (len(_PACKED) // 2, _PACKED[: len(_PACKED) // 2]),
    ),
}


class Site(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    hits: ClassVar[list[str]] = []
    port: ClassVar[int] = 0

    def do_GET(self) -> None:
        self.hits.append(f"{self.headers['Host']}{self.path}")
        self.close_connection = True
        if self.path in _CUT:
            return self._cut(*_CUT[self.path])
        status, headers, body = 200, {"Content-Type": "text/html"}, b"<title>Fixture</title>Ready"
        if self.path == "/seed":
            headers["Set-Cookie"] = "hearth_fixture=synthetic; HttpOnly; Path=/"
        elif self.path == "/elsewhere":
            status, headers = 302, {"Location": f"http://localhost:{self.port}/report"}
        elif self.path in FILES:
            if "hearth_fixture=synthetic" in self.headers.get("Cookie", ""):
                status, headers, body = FILES[self.path]
            else:
                status, body = 401, b"<title>Sign in</title><h1>Sign in to continue</h1>"
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        promised = len(body) + (1000 if self.path == "/dropped" else 0)
        self.send_header("Content-Length", str(promised))
        self.end_headers()
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            self.wfile.write(body)

    def _cut(self, headers: dict[str, str], body: bytes) -> None:
        self.send_response(200)
        for name, value in {"Content-Type": "text/csv", "Connection": "close", **headers}.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def site() -> Iterator[str]:
    Site.hits = []
    with serve_loopback(Site) as port:
        Site.port = port
        yield f"http://127.0.0.1:{port}"


def _named(root: Path) -> list[Path]:
    return list(root.rglob(f"{NAME}*"))


async def _cli(*arguments: str) -> str:
    process = await asyncio.create_subprocess_exec(
        str(Path(sys.executable).with_name("hearth")),
        *arguments,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await asyncio.wait_for(process.communicate(), 45)
    assert process.returncode == 0, stderr.decode()
    return stdout.decode()


def _holding(root: Path, words: bytes) -> list[str]:
    return [str(p) for p in root.rglob("*") if p.is_file() and words in p.read_bytes()]


async def test_signed_in_files_are_read_and_kept_nowhere(profile: Path, site: str) -> None:
    extension = install(paths(), profile)
    home = paths().home
    try:
        await ensure_running()
        async with browser_driver(extension, profile, site) as driver:
            await driver.command("seed", url=site + "/seed")
            public = await cli_read(site + "/report", connected=False)
            assert not public.ok
            await driver.command("connect")
            await wait_connected()
            await driver.command("grant")
            tabs = await driver.command("tabs")

            report = await cli_read(site + "/report", connected=True)
            assert report.ok, (report.error, report.meta)
            assert report.content_type == "pdf" and report.tier == "connected_browser"
            assert f"Sheet 3 lists the {MARK} lamps" in report.markdown
            assert "connected_browser_uncached" in report.diagnostics.warnings
            large = await cli_read(site + "/large", connected=True)
            assert large.ok and f"Sheet 20 lists the {MARK} lamps" in large.markdown, large.error
            table = await cli_read(site + "/table", connected=True)
            assert table.ok and table.markdown.encode() == _CSV, table.error
            book = await cli_read(site + "/book", connected=True)
            assert book.ok and "| Harbour | 42 |" in book.markdown, book.error
            data = await cli_read(site + "/data", connected=True)
            assert data.ok and data.content_type == "json" and MARK in data.markdown

            page = await _cli(
                "scrape", site + "/report", "--browser", "connected", "--first-page=2"
            )
            assert "Sheet 2 lists" in page and "Sheet 1 lists" not in page
            question = ("scrape", site + "/report", "--browser", "connected", "--query")
            assert "Sheet 3 lists" in await _cli(*question, "what is listed on sheet 3")
            question = ("scrape", site + "/table", "--browser", "connected", "--query")
            assert "harbour,42" in await _cli(*question, "harbour")
            question = ("scrape", site + "/book", "--browser", "connected", "--query")
            assert "42" in await _cli(*question, "Harbour")
            dropped = await cli_read(site + "/dropped", connected=True)
            assert dropped.error == "Connected browser: navigation_failed"
            for path in _CUT:
                cut = await cli_read(site + path, connected=True)
                assert cut.ok and UNCONFIRMED in cut.diagnostics.warnings, path

            archive = await cli_read(site + "/archive", connected=True)
            assert archive.error == "Connected browser: unsupported_document"
            denied = await cli_read(site + "/denied", connected=True)
            assert denied.status == "blocked" and denied.http_status == 403
            gone = await cli_read(site + "/gone", connected=True)
            assert gone.status == "not_found" and gone.http_status == 404
            moved = await cli_read(site + "/elsewhere", connected=True)
            assert moved.status == "blocked" and not moved.markdown
            assert f"localhost:{Site.port}/report" not in Site.hits

            # Each read asked the site again, and closed its tab.
            again = await cli_read(site + "/report", connected=True)
            assert again.ok and not again.cached
            assert Site.hits.count(f"127.0.0.1:{Site.port}/report") == 5
            assert await driver.command("tabs") == tabs
            assert _holding(home, MARK.encode()) == []
            assert not (home / "run" / "pdf").exists()
            assert not list((Path.home() / "Downloads").glob(f"{NAME}*"))
            assert _named(profile) == []
    finally:
        await stop_fixture_daemon()
