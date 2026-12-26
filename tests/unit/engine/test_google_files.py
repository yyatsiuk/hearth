"""A public file behind a Google address is read from that site's own export address."""

from collections.abc import AsyncIterator
from io import BytesIO

import httpx
import openpyxl
import pytest

from hearth.config import PolicySettings, Settings
from hearth.engine import Engine
from hearth.engine.adapters import google_files
from hearth.engine.direct.client import DirectClient
from hearth.models import ScrapeOptions
from hearth.reading.focus import focused
from hearth.text.urls import normalize_url
from tests.support.engine_defaults import NullCache, SchemeGate

FILE = "1AbcdefGhijklMnopqrsTuvwxyz_0123456789"
DOCS = "https://docs.google.com"
DRIVE = "https://drive.google.com"
NOTES = (
    "# Orchard notes\n\nSee [the list](https://example.com/list).\n\n"
    "| Tree | Count |\n| --- | --- |\n| pear | 4 |\n\n![][image1]\n\n"
    "[image1]: <data:image/png;base64,iVBORw0KGgo=>\n"
)


@pytest.mark.parametrize(
    ("address", "export"),
    [
        (f"{DOCS}/document/d/{FILE}/edit?tab=t.0", f"document/d/{FILE}/export?format=md"),
        (f"{DOCS}/document/u/0/d/{FILE}/preview", f"document/d/{FILE}/export?format=md"),
        (f"{DOCS}/document/d/{FILE}?usp=sharing", f"document/d/{FILE}/export?format=md"),
        (f"{DOCS}/spreadsheets/d/{FILE}/edit", f"spreadsheets/d/{FILE}/export?format=xlsx"),
        (
            f"{DOCS}/spreadsheets/d/{FILE}/edit?gid=3#gid=7",
            f"spreadsheets/d/{FILE}/export?format=csv&gid=7",
        ),
        (f"{DOCS}/presentation/d/{FILE}/view", f"presentation/d/{FILE}/export/pptx"),
    ],
)
def test_a_copied_address_names_its_export(address: str, export: str) -> None:
    found = google_files.target(address)
    assert found is not None and found.address == f"{DOCS}/{export}"


def test_a_drive_file_keeps_its_resource_key() -> None:
    found = google_files.target(f"{DRIVE}/file/d/{FILE}/view?usp=sharing&resourcekey=0-k")
    assert found is not None
    assert found.address == f"{DRIVE}/uc?export=download&id={FILE}&resourcekey=0-k"


@pytest.mark.parametrize(
    "address",
    [
        f"{DOCS}/document/d/e/2PACX-{FILE}/pub",
        f"{DOCS}/spreadsheets/d/e/2PACX-{FILE}/pubhtml",
        f"{DOCS}/document/d/{FILE}/pub",
        f"{DOCS}/document/d/{FILE}/export?format=txt",
        f"{DRIVE}/drive/folders/{FILE}",
        f"https://example.com/document/d/{FILE}/edit",
    ],
)
def test_published_and_other_pages_stay_ordinary(address: str) -> None:
    assert google_files.target(address) is None


def test_two_sheets_of_one_workbook_are_two_pages() -> None:
    base = f"{DOCS}/spreadsheets/d/{FILE}/edit#gid="
    assert normalize_url(f"{base}1", keep_route=True) != normalize_url(f"{base}2", keep_route=True)


def _book() -> bytes:
    book = openpyxl.Workbook()
    for row in (("tree", "count"), ("pear", 4), ("plum", 9)):
        book.active.append(row)
    stream = BytesIO()
    book.save(stream)
    return stream.getvalue()


def _attached(body: bytes | str, mime: str) -> httpx.Response:
    headers = {"Content-Type": mime, "Content-Disposition": 'attachment; filename="f"'}
    return httpx.Response(200, content=body, headers=headers)


ASKED: list[str] = []


def _site(request: httpx.Request) -> httpx.Response:
    url = str(request.url)
    ASKED.append(url)
    if "/export" in url and FILE in url:
        kind = request.url.path.split("/")[1]
        away = f"https://files.googleusercontent.com/x?from={kind}"
        if "format=xlsx" in url:
            away = "https://files.googleusercontent.com/book"
        return httpx.Response(307, headers={"Location": away})
    if url.endswith("from=document"):
        return _attached(NOTES, "text/x-markdown; charset=utf-8")
    if url.endswith("/book"):
        return _attached(_book(), "application/octet-stream")
    if "shared00" in url:
        return _attached("Plums ripen in August.", "text/plain")
    if "private0" in url:
        return httpx.Response(302, headers={"Location": "https://accounts.google.com/login"})
    if url.startswith("https://accounts.google.com"):
        return httpx.Response(200, html="<title>Sign in</title>")
    if "bigfile0" in url:
        return httpx.Response(200, html="<title>Google Drive - Virus scan warning</title>")
    if "/open?" in url:
        away = f"{DOCS}/document/d/{FILE}/edit?usp=drive_open"
        return httpx.Response(307, headers={"Location": away})
    return httpx.Response(404, html="<title>Page Not Found</title>")


@pytest.fixture
async def engine() -> AsyncIterator[Engine]:
    ASKED.clear()
    settings = Settings(policy_defaults=PolicySettings(allow_private_hosts=True))
    gate = SchemeGate()
    built = Engine(
        settings,
        gate=gate,
        cache=NullCache(),
        direct=DirectClient(gate, transport=httpx.MockTransport(_site)),
    )
    yield built
    await built.close()


async def test_a_document_reads_as_markdown_without_its_pictures(engine: Engine) -> None:
    address = f"{DOCS}/document/d/{FILE}/edit?usp=sharing"
    found = await engine.scrape(address, ScrapeOptions(fresh=True))
    assert found.status == "ok" and found.url == found.final_url == address
    assert "# Orchard notes" in found.markdown and "| pear | 4 |" in found.markdown
    assert "[the list](https://example.com/list)" in found.markdown
    assert "base64" not in found.markdown and "delimited" not in found.meta


async def test_an_open_link_is_read_as_the_kind_it_leads_to(engine: Engine) -> None:
    found = await engine.scrape(f"{DRIVE}/open?id={FILE}", ScrapeOptions(fresh=True))
    assert found.status == "ok" and "# Orchard notes" in found.markdown


async def test_a_shared_drive_file_is_read_as_a_file(engine: Engine) -> None:
    address = f"{DRIVE}/file/d/{'shared00' * 3}/view"
    found = await engine.scrape(address, ScrapeOptions(fresh=True))
    assert (found.status, found.url, found.markdown) == ("ok", address, "Plums ripen in August.")


async def test_a_row_query_reads_a_workbook(engine: Engine) -> None:
    with focused("plum", 4000):
        found = await engine.scrape(f"{DOCS}/spreadsheets/d/{FILE}/edit", ScrapeOptions(fresh=True))
    assert found.status == "ok" and "plum" in found.markdown and "pear" not in found.markdown


@pytest.mark.parametrize(
    ("ident", "status", "kind"),
    [
        ("private0" * 3, "login_wall", "login_wall"),
        ("missing0" * 3, "not_found", "http_404"),
        ("bigfile0" * 3, "unsupported", "download_confirm"),
    ],
)
async def test_a_file_that_cannot_be_read_says_why_in_one_step(
    engine: Engine, ident: str, status: str, kind: str
) -> None:
    address = f"{DRIVE}/file/d/{ident}/view"
    found = await engine.scrape(address, ScrapeOptions(fresh=True))
    assert (found.status, found.url) == (status, address)
    assert found.block is not None and found.block.kind == kind
    assert all(ident in asked or "accounts.google" in asked for asked in ASKED), ASKED
