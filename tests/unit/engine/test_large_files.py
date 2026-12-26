"""Long PDFs, and data files at addresses that do not say what they are."""

from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler
from typing import ClassVar

import pytest

from hearth.config import Settings
from hearth.engine import Engine
from hearth.engine.direct.client import PDF_CAP, PICTURE_CAP, TEXT_CAP, size_cap
from hearth.models import ScrapeOptions
from hearth.reading.focus import focused, previewing
from tests.support.loopback_site import serve_loopback
from tests.support.slow_file import padded_pdf, slow_file

_ROWS = "".join(f"{n},Port {n % 7},red,{2000 + n % 9}\n" for n in range(1, 301))
_CSV = ("id,harbour,lamp_colour,year\n" + _ROWS).encode()


@dataclass
class _Portal:
    sized: bool = True  # Whether the answer says its length.
    asked: list[str] = field(default_factory=list)
    port: int = 0

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/items/7/csv"


class _Handler(BaseHTTPRequestHandler):
    portal: ClassVar[_Portal]

    def log_message(self, format: str, *args: object) -> None:
        pass

    def do_GET(self) -> None:
        self.portal.asked.append(self.path)
        if self.path == "/items/7/csv":
            self.send_response(302)
            self.send_header("Location", "/store/abc")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Disposition", 'attachment; filename="lamps.csv"')
        if self.portal.sized:
            self.send_header("Content-Length", str(len(_CSV)))
        self.end_headers()
        try:
            self.wfile.write(_CSV)
        except OSError:
            self.close_connection = True


@pytest.fixture(params=[True, False], ids=["sized", "unsized"])
def portal(request: pytest.FixtureRequest) -> Iterator[_Portal]:
    site = _Portal(sized=request.param)
    with serve_loopback(type("Handler", (_Handler,), {"portal": site})) as port:
        site.port = port
        yield site


@pytest.fixture
async def engine() -> AsyncIterator[Engine]:
    settings = Settings(
        policy_defaults={
            "allow_private_hosts": True,
            "default_min_interval_s": 0,
            "default_jitter_s": 0,
        },
        http_first={"enabled": False},
        browser_http={"public_html": True},  # The plain read; tests/browser has Chrome's.
    )
    async with Engine(settings) as engine:
        yield engine


async def test_a_data_file_named_only_by_its_response_is_read_as_a_table(
    portal: _Portal, engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("hearth.engine.direct.client.TEXT_CAP", 2048)
    with previewing(True):
        first = await engine.scrape(portal.url, ScrapeOptions(fallback=False))
    assert first.ok and first.meta.get("table_preview") == "true", first.block
    assert "| Port 1 |" in first.markdown and "4 columns" in first.markdown
    # The plain read stops at the headers, then the file is downloaded once.
    assert portal.asked.count("/store/abc") == 2
    with focused("id 250", 2400):
        rows = await engine.scrape(portal.url, ScrapeOptions(fallback=False))
    assert rows.ok and "Rows: 1 matched" in rows.markdown and "| 250 |" in rows.markdown


async def test_a_long_data_file_without_a_query_names_the_next_step(
    portal: _Portal, engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("hearth.engine.direct.client.TEXT_CAP", 2048)
    whole = await engine.scrape(portal.url, ScrapeOptions(fallback=False))
    assert whole.block is not None and whole.block.kind == "size_limit"
    assert "query" in whole.block.suggestion


async def test_a_pdf_over_fifty_mebibytes_is_read(engine: Engine) -> None:
    body = padded_pdf(4, padding=14_000_000)
    assert len(body) > 55_000_000
    with slow_file(body) as site:
        site.speed = 1e9
        document = await engine.scrape(site.url(), ScrapeOptions(fallback=False, timeout_s=90))
    assert document.ok and "Sheet 4 lists" in document.markdown, document.block


@pytest.mark.parametrize(
    ("content_type", "disposition", "path", "expected"),
    [
        ("application/octet-stream", 'attachment; filename="a.csv"', "/items/7/csv", True),
        ("application/octet-stream", "", "/store/a.xlsx", True),
        ("text/csv; charset=utf-8", "", "/dump/7", True),
        ("application/octet-stream", "attachment; filename=a.bin", "/get/7", False),
        ("text/html", 'attachment; filename="a.csv"', "/a.csv", False),
    ],
)
def test_what_a_response_says_is_a_data_file(
    content_type: str, disposition: str, path: str, expected: bool
) -> None:
    from hearth.engine.table.delimited import names_data_file  # noqa: PLC0415

    assert names_data_file(content_type, disposition, path) is expected


@pytest.mark.parametrize(
    ("content_type", "cap"),
    [
        ("image/jpeg", PICTURE_CAP),
        ("image/svg+xml; charset=utf-8", TEXT_CAP),
        ("application/pdf", PDF_CAP),
        ("text/html", TEXT_CAP),
    ],
)
def test_a_photo_may_be_larger_than_a_page(content_type: str, cap: int) -> None:
    assert size_cap(content_type) == cap
