"""Header rows under title blocks, zipped data files, year columns and large whole reads."""

import io
import re
import time
import zipfile
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx
import pytest
from mcp.types import CallToolResult
from openpyxl import Workbook
from openpyxl.worksheet.worksheet import Worksheet

from hearth.config import Settings
from hearth.engine.direct.client import BodyTooLarge, DirectClient
from hearth.engine.router import Engine
from hearth.engine.table.read import fetch_table
from hearth.engine.table.scan import scan
from hearth.mcp import server as mcp_server
from hearth.models import Document, ScrapeOptions
from hearth.reading.focus import Focus
from hearth.tools.requests import ScrapeRequest
from tests.support.engine_defaults import SchemeGate
from tests.support.reply_service import installed_replies

_JULY = "Total Population,\nas of 1 July (thousands)"


def _titled_sheet(sheet: Worksheet, rows: list[tuple[str, int, float]]) -> None:
    for _ in range(3):
        sheet.append([])
    for title in ("United Nations", "Population Division", "", "World Population Prospects"):
        sheet.append([None, None, title])
    sheet.append([None, None, "Suggested citation: United Nations (2024).\n\tOnline Edition."])
    sheet.append([None, None, None, None, "Population"])
    sheet.append(["Index", "Variant", "Region, country or area", "Year", _JULY, "Births"])
    for index, (place, year, people) in enumerate(rows, start=1):
        sheet.append([index, sheet.title, place, year, people, 7000 + index])


def _titled_workbook(path: Path) -> Path:
    """The UN population workbook's shape: titles, a citation and a group label above it."""
    book = Workbook()
    book.active.title = "Estimates"
    _titled_sheet(
        book.active,
        [
            ("World", 2000, 6171702.993),
            ("Nigeria", 1999, 119502.211),
            ("Nigeria", 2000, 122851.979),
            ("Nigeria", 2010, 160952.853),
            ("Nigeria", 2020, 208327.405),
            ("Kenya", 2020, 51985.780),
        ],
    )
    _titled_sheet(book.create_sheet("Medium variant"), [("Nigeria", 2030, 262580.426)])
    book.save(path)
    return _shared_strings(path)


_INLINE = re.compile(r'<c ([^>]*?)t="inlineStr"><is><t[^>]*>(.*?)</t></is></c>', re.S)
_STRINGS = "application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"


def _shared_strings(path: Path) -> Path:
    """Store text cells in a shared string table, as Excel does (openpyxl writes them inline).

    The scanner skips undecoded rows by their shared strings; inline text is always decoded.
    """
    with zipfile.ZipFile(path) as source:
        parts = {name: source.read(name).decode() for name in source.namelist()}
    table: list[str] = []

    def shared(match: re.Match[str]) -> str:
        table.append(match[2])
        return f'<c {match[1]}t="s"><v>{len(table) - 1}</v></c>'

    for name in [name for name in parts if name.startswith("xl/worksheets/sheet")]:
        parts[name] = _INLINE.sub(shared, parts[name])
    items = "".join(f'<si><t xml:space="preserve">{text}</t></si>' for text in table)
    parts["xl/sharedStrings.xml"] = (
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        f'count="{len(table)}" uniqueCount="{len(table)}">{items}</sst>'
    )
    override = f'<Override PartName="/xl/sharedStrings.xml" ContentType="{_STRINGS}"/>'
    parts["[Content_Types].xml"] = parts["[Content_Types].xml"].replace(
        "</Types>", override + "</Types>"
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as target:
        for name, text in parts.items():
            target.writestr(name, text)
    return path


def test_header_under_a_title_block_with_a_multi_line_column_name(tmp_path: Path) -> None:
    book = _titled_workbook(tmp_path / "indicators.xlsx")
    text = scan(book, "Nigeria 2000 2010 2020 Total Population, as of 1 July (thousands)", 2400)
    assert "Rows: 3 matched" in text and "United Nations" not in text
    assert "Total Population, as of 1 July (thousands)" in text
    for row in ("| Nigeria | 2000 | 122851.979 |", "| Nigeria | 2010 | 160952.853 |"):
        assert row in text
    assert "| Nigeria | 2020 | 208327.405 |" in text and "1999" not in text


def test_a_later_sheet_finds_its_header_after_an_earlier_sheet_matched(tmp_path: Path) -> None:
    text = scan(_titled_workbook(tmp_path / "indicators.xlsx"), "Nigeria", 2400)
    estimates, _, medium = text.partition("Medium variant\n")
    assert estimates.count("| Index | Variant | Region, country or area | Year |") == 1
    assert medium.startswith("| Index | Variant | Region, country or area | Year |")
    assert "| 1 | Medium variant | Nigeria | 2030 |" in medium


def test_a_sheet_whose_first_row_is_the_header_keeps_it(tmp_path: Path) -> None:
    # The first header cell is blank (a row-number column), so the header fills fewer
    # cells than its data rows.
    path = tmp_path / "rates.xlsx"
    book = Workbook()
    for row in ([None, "site", "year", "rate"], [1, "Elm", 2020, 3.5], [2, "Oak", 2020, 4.5]):
        book.active.append(row)
    book.save(path)
    text = scan(path, "Oak rate", 400)
    assert "1 matched" in text and "| 2 | Oak | 2020 | 4.5 |" in text


def test_a_csv_with_a_one_line_title(tmp_path: Path) -> None:
    path = tmp_path / "hours.csv"
    path.write_text(
        '"Average annual hours worked, by country, 2023"\n'
        "country,code,year,hours,source\n"
        "Germany,DEU,2023,1338.8,survey\n"
        "Korea,KOR,2023,1872,survey\n",
        encoding="utf-8",
    )
    text = scan(path, "Korea hours", 400)
    assert "1 matched" in text and "| country | code | year | hours |" in text
    assert "| Korea | KOR | 2023 | 1872 |" in text and "Average annual" not in text


def _zipped(members: dict[str, str], method: int = zipfile.ZIP_DEFLATED) -> bytes:
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", method) as archive:
        for name, text in members.items():
            archive.writestr(name, text)
    return stream.getvalue()


# FAOSTAT's regional bulk file: one row per area, item and element, a value, flag and note
# column per year, beside small code and flag lists.
_WIDE = "Area Code,Area,Item Code,Item,Element Code,Element,Unit," + ",".join(
    f"Y{year},Y{year}F,Y{year}N" for year in range(2014, 2024)
)


def _wide_row(area: str, item: str, element: str, unit: str, base: int) -> str:
    cells = ",".join(f"{base + year}.000000,A," for year in range(10))
    return f'21,"{area}",656,"{item}",5910,"{element}",{unit},{cells}'


_TRADE = "\n".join(
    [
        _WIDE,
        _wide_row("Brazil", "Coffee, green", "Export quantity", "t", 2_000_000),
        _wide_row("Brazil", "Coffee, green", "Export value", "1000 USD", 5_000_000),
        _wide_row("Brazil", "Coffee, roasted", "Export quantity", "t", 30_000),
        _wide_row("Colombia", "Coffee, green", "Export quantity", "t", 700_000),
        *[_wide_row("Peru", f"Item {n}", "Import quantity", "t", n) for n in range(60)],
    ]
)
_FILES = {
    "Trade_E_Americas.csv": _TRADE,
    "Trade_E_Flags.csv": "Flag,Description\nA,Official value\n",
    "Trade_E_ItemCodes.csv": "Item Code,Item\n656,Coffee green\n",
}


@pytest.fixture
def serve(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, httpx.Response]]:
    """Responses by URL for the direct reader, with a small inline cap."""
    monkeypatch.setattr("hearth.engine.direct.client.TEXT_CAP", 1024)
    yield {}


def _client(responses: dict[str, httpx.Response]) -> DirectClient:
    def respond(request: httpx.Request) -> httpx.Response:
        return responses[str(request.url)]

    return DirectClient(SchemeGate(), transport=httpx.MockTransport(respond))


async def test_zipped_csv_reads_the_data_member_and_each_asked_year(
    serve: dict[str, httpx.Response],
) -> None:
    url = "https://bulks.example/production/Trade_E_Americas.zip"
    body = _zipped(_FILES)
    serve[url] = httpx.Response(
        200, content=body, headers={"content-type": "application/x-zip-compressed"}
    )
    query = "Brazil Coffee, green Export quantity 2015 2016 2017 2018 2019 2020 2021 2022"
    async with _client(serve) as client:
        doc = await fetch_table(
            client, url, Focus(query, 2400), ScrapeOptions(), time.monotonic() + 20
        )
    assert isinstance(doc, Document) and doc.ok and doc.content_type == "text"
    text = doc.markdown
    assert f"ZIP ({len(body):,} bytes); rows from Trade_E_Americas.csv" in text
    assert "Also in the archive: Trade_E_Flags.csv, Trade_E_ItemCodes.csv." in text
    assert "Rows: 1 matched" in text and "Each asked year column is a line." in text
    assert "| Area | Item Code | Item | Element Code | Element | Unit | Year | Value |" in text
    for year in range(2015, 2023):
        value = 2_000_000 + year - 2014
        line = f"| Brazil | 656 | Coffee, green | 5910 | Export quantity | t | {year} | {value}"
        assert line in text
    assert "| 2014 |" not in text and "| 2023 |" not in text and "Colombia" not in text


class _Recorded(httpx.AsyncByteStream):
    """A body that records whether anyone started reading it."""

    def __init__(self) -> None:
        self.read = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        self.read = True
        yield b"PK\x03\x04"


async def test_a_file_over_the_cap_names_its_size_without_downloading_it(
    serve: dict[str, httpx.Response], monkeypatch: pytest.MonkeyPatch
) -> None:
    url = "https://bulks.example/production/All_Data.zip"
    body = _Recorded()
    monkeypatch.setattr("hearth.engine.table.read.TRANSFER_LIMIT", 96 * 1024)
    serve[url] = httpx.Response(
        200,
        stream=body,
        headers={"content-type": "application/zip", "content-length": "273514210"},
    )
    async with _client(serve) as client:
        with pytest.raises(BodyTooLarge) as error:
            await fetch_table(client, url, Focus("Brazil", 400), ScrapeOptions(), 1e12)
    message = str(error.value)
    assert "the file is 260.8 MiB (273,514,210 bytes)" in message
    assert "a row query reads data files up to 96.0 KiB" in message and not body.read


async def test_an_archive_of_something_else_keeps_the_ordinary_cap(
    serve: dict[str, httpx.Response],
) -> None:
    url = "https://code.example/releases/tool-1.0.zip"
    body = _zipped(
        {"tool/main.py": "print('x')\n" * 400, "tool/README.md": "A tool."}, zipfile.ZIP_STORED
    )
    serve[url] = httpx.Response(200, content=body, headers={"content-type": "application/zip"})
    async with _client(serve) as client:
        with pytest.raises(BodyTooLarge, match="Response exceeds size cap of 1024 bytes"):
            await fetch_table(client, url, Focus("main", 400), ScrapeOptions(), 1e12)


@pytest.mark.slow
async def test_a_shown_whole_read_of_a_large_file_lists_columns_and_how_to_query(
    serve: dict[str, httpx.Response], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    url = "https://data.example/indicators.xlsx"
    serve[url] = httpx.Response(
        200,
        content=_titled_workbook(tmp_path / "book.xlsx").read_bytes(),
        headers={"content-type": "application/octet-stream"},
    )
    engine = Engine(Settings(), gate=SchemeGate(), direct=_client(serve))

    async def scrape(body: ScrapeRequest) -> Document:
        return await engine.scrape(body.url, body.options)

    try:
        installed_replies(monkeypatch, scrape=scrape)
        reply = await mcp_server.server.call_tool(
            "scrape", {"url": url, "offset": 1_500_000, "max_chars": 3000, "fallback": False}
        )
        assert isinstance(reply, CallToolResult) and not reply.is_error
        text = "\n".join(item.text for item in reply.content if item.type == "text")
        assert "size_limit" not in text and "Status: ok" in text
        assert "over the 1.0 KiB limit for reading a file whole, so offset cannot page it" in text
        assert "A query reads all of its rows" in text
        assert "Sheet Estimates: 6 columns: Index, Variant, Region, country or area, Year, " in text
        assert "Total Population, as of 1 July (thousands), Births" in text
        assert "| 1 | Estimates | World | 2000 |" in text
        rows = await mcp_server.server.call_tool(
            "scrape", {"url": url, "query": "Kenya 2020 Births", "fallback": False}
        )
        assert isinstance(rows, CallToolResult)
        found = "\n".join(item.text for item in rows.content if item.type == "text")
        assert "| Kenya | 2020 | 7006 |" in found
    finally:
        await engine.close()


@pytest.mark.parametrize(
    ("metadata", "header"),
    [
        ("Unit,%\n", "Annual change (%)"),
        ("Unit,%\nUnit,index\n", "Annual change"),
        ("Unit,\n", "Annual change"),
        ("", "Annual change"),
    ],
)
def test_only_an_unambiguous_series_metadata_unit_labels_the_value(
    tmp_path: Path, metadata: str, header: str
) -> None:
    path = tmp_path / "series.csv"
    path.write_text(
        f"Title,Annual change\nSeries ID,X5\n{metadata}2022 NOV,3.4\n2022 DEC,6.5\nUnit,late\n",
        encoding="utf-8",
    )
    reply = scan(path, "2022 DEC Annual change", 500)
    assert f"| Title | {header} |" in reply and "| 2022 DEC | 6.5 |" in reply


def test_a_unit_in_ordinary_data_is_not_metadata(tmp_path: Path) -> None:
    path = tmp_path / "marks.csv"
    path.write_text("Team,Score\nUnit,15\nAmber,20\n", encoding="utf-8")
    assert "| Team | Score |" in scan(path, "Amber Score", 500)


def test_metadata_values_and_existing_column_units_are_preserved(tmp_path: Path) -> None:
    path = tmp_path / "readings.csv"
    path.write_text("Title,Rate\nSeries ID,X7\nUnit,%\n2022 JAN,11\n", encoding="utf-8")
    meta = scan(path, "X7 Rate", 600)
    assert "| Series ID | X7 |" in meta and "(%)" not in meta
    path.write_text(
        path.read_text(encoding="utf-8").replace("Title,Rate", "Title,Rate (%)"), encoding="utf-8"
    )
    assert "| Title | Rate (%) |" in scan(path, "2022 JAN", 600)


@pytest.mark.parametrize(
    ("block", "label"),
    [
        ("Unit,metres", "Level (metres)"),
        ("Unit,metres\nUnit,feet", "Level"),
        ("Series ID,X5\nUnit,", "Level"),
    ],
)
def test_explicit_unit_above_the_period_header(tmp_path: Path, block: str, label: str) -> None:
    path = tmp_path / "levels.csv"
    path.write_text(f"{block}\nDate,Level\n2022-03-01,13\n", encoding="utf-8")
    reply = scan(path, "2022-03-01 Level", 600)
    assert f"| Date | {label} |" in reply and "| 2022-03-01 | 13 |" in reply
