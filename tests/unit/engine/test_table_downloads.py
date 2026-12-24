"""Data files under generic media types, refused plain requests and few wide matched rows."""

import io
import zipfile
from pathlib import Path

import httpx
import pytest

from hearth.config import Settings
from hearth.engine.direct.client import BodyTooLarge, DirectClient
from hearth.engine.router import Engine
from hearth.engine.table.scan import scan
from hearth.models import ScrapeOptions
from hearth.reading.focus import focused
from tests.support.browser_read import install_browser_read
from tests.support.engine_defaults import SchemeGate

# The shape of the Labor Department's childcare file: a county row with a few hundred
# measures; the archive holds it alone, stored uncompressed.
_COLUMNS = [
    "state_name",
    "state_abbreviation",
    "county_name",
    "county_fips_code",
    "studyyear",
    *[f"measure_{n}" for n in range(40)],
    "mcbto5",
    "mcinfant",
    "mfccbto5",
]


def _county(state: str, county: str, fips: int, year: int, price: str) -> str:
    cells = [state, state[:2].upper(), county, str(fips), str(year), *["1.5"] * 40]
    return ",".join([*cells, price, "480.10", "375.03"])


_CHILDCARE = "\n".join(
    [
        ",".join(_COLUMNS),
        *[_county("Alabama", f"County {n}", 1000 + n, 2022, "104.95") for n in range(30)],
        _county("California", "Juniper County", 6997, 2021, "530.00"),
        _county("California", "Juniper County", 6997, 2022, "554.56"),
        _county("California", "Larch County", 6998, 2022, "560.00"),
    ]
)


def _zip(members: dict[str, bytes]) -> bytes:
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_STORED) as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return stream.getvalue()


def _engine(responses: dict[str, httpx.Response]) -> Engine:

    def respond(request: httpx.Request) -> httpx.Response:
        return responses[str(request.url)]

    gate = SchemeGate()
    engine = Engine(
        Settings(), gate=gate, direct=DirectClient(gate, transport=httpx.MockTransport(respond))
    )
    return engine


async def test_a_zipped_csv_served_as_generic_binary_is_read_past_the_inline_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("hearth.engine.direct.client.TEXT_CAP", 2048)
    url = "https://data.example/catalog/WB_ndcp.zip"
    body = _zip({"2024-11-20 15_29_00 -0500_chunk_1.csv": _CHILDCARE.encode()})
    response = httpx.Response(200, content=body, headers={"content-type": "binary/octet-stream"})
    engine = _engine({url: response})
    try:
        with focused("Juniper County California 2022 MCBto5", 2400):
            doc = await engine.scrape(url, ScrapeOptions(fallback=False))
    finally:
        await engine.close()
    assert doc.ok and doc.content_type == "text", doc.block
    assert "rows from 2024-11-20 15_29_00 -0500_chunk_1.csv" in doc.markdown
    assert "Rows: 1 matched" in doc.markdown and "| 554.56 |" in doc.markdown
    assert "mcbto5" in doc.markdown and "530.00" not in doc.markdown


async def test_a_zip_of_images_under_the_same_type_is_not_a_table() -> None:
    url = "https://data.example/press/photos.zip"
    body = _zip({"photos/a.png": b"\x89PNG\r\n\x1a\n\x00\x00" * 40, "photos/b.png": b"\x89PNG"})
    response = httpx.Response(200, content=body, headers={"content-type": "binary/octet-stream"})
    engine = _engine({url: response})
    try:
        with focused("Juniper", 2400):
            doc = await engine.scrape(url, ScrapeOptions(fallback=False))
    finally:
        await engine.close()
    assert doc.status == "unsupported" and doc.block is not None and doc.block.kind == "binary"
    assert doc.meta.get("table_lookup") != "true"


async def test_a_refused_plain_request_and_a_file_too_large_for_the_browser_say_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = "https://agency.example/files/NDCP2022.xlsx"
    denied = httpx.Response(
        403,
        text="<HTML><HEAD><TITLE>Access Denied</TITLE></HEAD><BODY>Access Denied</BODY></HTML>",
        headers={"content-type": "text/html", "server": "AkamaiGHost"},
    )
    engine = _engine({url: denied})

    async def browser(*args: object, **kwargs: object) -> object:
        raise BodyTooLarge(
            "Browser response exceeds size cap of 5242880 bytes: the file is 87.4 MiB "
            "(91,646,976 bytes)"
        )

    install_browser_read(monkeypatch, engine, browser)
    try:
        with focused("Juniper County California 2022 MCInfant", 2400):
            doc = await engine.scrape(url, ScrapeOptions(fallback=False))
    finally:
        await engine.close()
    assert doc.status == "error" and doc.block is not None
    assert doc.block.kind == "size_limit"
    evidence = doc.block.evidence
    assert "the file is 87.4 MiB" in evidence and "HTTP 403" in evidence
    assert "plain HTTP request" in evidence and "the browser route carries 5.0 MiB" in evidence
    assert "network connection" not in doc.block.suggestion


def _wide(tmp_path: Path, rows: int) -> Path:
    path = tmp_path / "care.csv"
    header = "fips,state,state_abbr,county,year," + ",".join(f"m{n}_weekly" for n in range(9))
    lines = [header]
    for n in range(rows):
        values = ",".join(f"{500 + n}.{m}" for m in range(9))
        lines.append(f"0699{n},California,CA,Juniper County,2022,{values}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_one_matched_wide_row_shows_its_values(tmp_path: Path) -> None:
    path = _wide(tmp_path, 1)
    path.write_text(
        path.read_text(encoding="utf-8") + "06998,California,CA,Larch County,2022" + ",1" * 9,
        encoding="utf-8",
    )
    text = scan(path, "06990 Juniper County 2022", 4000)
    assert "Rows: 1 matched" in text and "No measure column named" not in text
    assert "county: Juniper County" in text and "m0_weekly: 500.0" in text
    assert "m8_weekly: 500.8" in text and "Larch" not in text


def test_many_matched_wide_rows_show_their_first_values_and_name_the_rest(tmp_path: Path) -> None:
    text = scan(_wide(tmp_path, 9), "Juniper County 2022", 4000)
    assert "Rows: 9 matched" in text and "| m0_weekly | m1_weekly |" in text
    assert "Columns not shown: m7_weekly, m8_weekly." in text


def test_a_matched_row_too_wide_for_the_reply_keeps_the_note(tmp_path: Path) -> None:
    path = _wide(tmp_path, 1)
    text = scan(path, "Juniper County 2022", 200)
    assert "Rows: 1 matched" in text and "No measure column named" in text
