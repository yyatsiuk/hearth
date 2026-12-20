"""A delimited file is read as the server declared it: TSV as a table, tabs as tabs, no header.

The media types that name CSV or TSV are one list for the download route and the inline route.
`text/csv; header=absent` (RFC 4180, section 3) says the first record is data.
"""

import csv
import zipfile
from pathlib import Path

import httpx
import pytest

from hearth.config import Settings
from hearth.engine.direct.client import DirectClient
from hearth.engine.router import Engine
from hearth.engine.table.delimited import DECLARED_TYPES, declaration, declared, delimited
from hearth.engine.table.read import _table_type
from hearth.engine.table.scan import scan
from hearth.models import Document, ScrapeOptions
from hearth.reading.focus import Export, exporting, focused, previewing
from tests.support.engine_defaults import SchemeGate

TSV = "City\tState\tCount\nBoston\tMA\t24\nDenver\tCO\t37\n"
RAW = "Albany,NY,500\nBoston,MA,420\nDenver,CO,120\n"
# A surname-first label has a comma in every line; the real separator is the tab.
NAMES = "Last, First\tScore\tStatus\nDoe, Jane\t77\tPass\nLee, Roy\t24\tFail\n"
TSV_TYPE = "text/tab-separated-values"


async def _read(
    url: str,
    body: str,
    mime: str,
    *,
    query: str | None = None,
    save: Export | None = None,
    preview: bool = False,
    **headers: str,
) -> Document:
    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=body.encode(), headers={"content-type": mime, **headers})

    gate = SchemeGate()
    engine = Engine(
        Settings(), gate=gate, direct=DirectClient(gate, transport=httpx.MockTransport(respond))
    )
    try:
        with focused(query, 2400), exporting(save), previewing(preview):
            return await engine.scrape(url, ScrapeOptions(fallback=False))
    finally:
        await engine.close()


def _saved(doc: Document) -> list[list[str]]:
    assert doc.ok and doc.meta.get("table_export"), doc.markdown[:300]
    text = Path(doc.meta["table_export"]).read_text(encoding="utf-8")
    assert not text.startswith("---"), "front matter was written into the data"
    return list(csv.reader(text.splitlines()))


def test_one_list_of_delimited_types_serves_both_routes() -> None:
    assert TSV_TYPE in DECLARED_TYPES and "text/csv" in DECLARED_TYPES
    for mime in [*DECLARED_TYPES, "application/vnd.sdmx.data+csv"]:
        assert _table_type(mime), mime
        assert declared(mime)


async def test_a_tsv_larger_than_the_text_cap_is_scanned_not_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("hearth.engine.direct.client.TEXT_CAP", 2048)
    body = "City\tState\tCount\n" + "Denver\tCO\t37\n" * 400 + "Boston\tMA\t24\n"
    assert len(body) > 2048
    doc = await _read("https://data.example/large.tsv", body, TSV_TYPE, query="Boston")
    assert doc.ok, doc.block
    assert "Rows: 1 matched" in doc.markdown and "| Boston | MA | 24 |" in doc.markdown


async def test_a_tsv_save_with_a_query_writes_the_matched_rows_as_csv() -> None:
    save = Export("Boston", "csv")
    doc = await _read("https://data.example/plain.tsv", TSV, TSV_TYPE, save=save)
    assert _saved(doc) == [["City", "State", "Count"], ["Boston", "MA", "24"]]
    assert "the query matched 1 rows" in doc.meta["saved_summary"]


@pytest.mark.parametrize("query", ["Boston", ""])
async def test_a_save_of_delimited_text_at_a_plain_address_runs_the_export(query: str) -> None:
    # No data file name, so the body is read inline and saved from the reading.
    doc = await _read(
        "https://data.example/rest/export.txt", TSV, TSV_TYPE, save=Export(query, "csv")
    )
    expected = [["City", "State", "Count"], ["Boston", "MA", "24"]]
    if not query:
        expected.append(["Denver", "CO", "37"])
    assert _saved(doc) == expected


@pytest.mark.parametrize("name", ["rows.csv", "rest/rows.txt"])
async def test_a_declared_headerless_csv_keeps_its_first_record_as_data(name: str) -> None:
    mime = "text/csv; header=absent"
    doc = await _read(f"https://data.example/{name}", RAW, mime, query="Albany")
    assert doc.ok and "Rows: 1 matched" in doc.markdown, doc.markdown
    assert "| Column 1 | Column 2 | Column 3 |" in doc.markdown
    assert "| Albany | NY | 500 |" in doc.markdown and "Boston" not in doc.markdown
    saved = await _read(f"https://data.example/{name}", RAW, mime, save=Export("", "csv"))
    assert _saved(saved) == [
        ["Column 1", "Column 2", "Column 3"],
        ["Albany", "NY", "500"],
        ["Boston", "MA", "420"],
        ["Denver", "CO", "120"],
    ]


async def test_a_header_present_or_unstated_still_finds_the_header() -> None:
    for mime in ("text/csv", 'text/csv; header="present"', "text/csv; charset=utf-8"):
        doc = await _read(
            "https://data.example/rows.csv", TSV.replace("\t", ","), mime, query="Boston"
        )
        assert "| City | State | Count |" in doc.markdown and "Column 1" not in doc.markdown


async def test_a_headerless_file_that_is_too_large_to_read_whole_previews_with_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("hearth.engine.direct.client.TEXT_CAP", 1024)
    body = RAW + "Fresno,CA,10\n" * 120
    doc = await _read("https://data.example/raw.csv", body, "text/csv; header=absent", preview=True)
    assert doc.ok and doc.meta.get("table_preview") == "true", doc.markdown[:300]
    assert "Column 1, Column 2, Column 3" in doc.markdown
    assert "| Albany | NY | 500 |" in doc.markdown


@pytest.mark.parametrize(
    ("url", "mime"),
    [
        ("https://data.example/names.tsv", TSV_TYPE),
        ("https://data.example/names.tsv", "text/plain"),
        ("https://data.example/rest/names.txt", TSV_TYPE),
    ],
)
async def test_commas_inside_tsv_fields_do_not_beat_the_tabs(url: str, mime: str) -> None:
    doc = await _read(url, NAMES, mime, query="Score")
    assert doc.ok, doc.block
    assert "77" in doc.markdown and "24" in doc.markdown and "Score" in doc.markdown
    assert "First\\tScore" not in doc.markdown
    saved = await _read(url, NAMES, mime, save=Export("", "csv"))
    assert _saved(saved) == [
        ["Last, First", "Score", "Status"],
        ["Doe, Jane", "77", "Pass"],
        ["Lee, Roy", "24", "Fail"],
    ]


async def test_a_declared_tsv_that_is_not_tab_separated_is_still_sniffed() -> None:
    doc = await _read(
        "https://data.example/mislabelled.tsv",
        TSV.replace("\t", ","),
        TSV_TYPE,
        query="Boston",
    )
    assert "Rows: 1 matched" in doc.markdown and "| Boston | MA | 24 |" in doc.markdown


def test_the_declaration_comes_from_the_media_type_the_file_name_and_the_address() -> None:
    assert declaration(TSV_TYPE).delimiter == "\t"
    assert (
        declaration("application/octet-stream", 'attachment; filename="rain.tsv"').delimiter == "\t"
    )
    assert declaration("text/plain", "", "/files/rain.tsv.gz").delimiter == "\t"
    assert declaration("text/csv").delimiter == "" and declaration("text/plain").delimiter == ""
    assert not declaration("text/csv; header=absent").header
    assert not declaration('text/csv; charset=utf-8; Header="Absent"').header
    assert declaration("text/csv; header=present").header and declaration("text/csv").header
    # Only a delimited type can say its header is absent.
    assert declaration("text/plain; header=absent").header


def test_a_zipped_tsv_is_read_by_its_member_name(tmp_path: Path) -> None:
    path = tmp_path / "bundle.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("notes.txt", "x")
        archive.writestr("names.tsv", NAMES)
    # Nothing declares a tab but the member's own name.
    text = scan(path, "Score", 2400)
    assert "77" in text and "First\\tScore" not in text


def test_a_declared_headerless_file_of_repeated_values_is_still_a_table() -> None:
    # `0,0,0,0` fails the header test (a header's labels differ) but is a data row here.
    body = "0,0,0,0\n0,0,0,0\n1,2,3,4\n"
    assert not delimited(body, declared_csv=True)
    assert delimited(body, declared_csv=True, header=False)
