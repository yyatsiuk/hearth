"""A text body that is CSV reads as a table whatever media type its server gives it."""

from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from hearth.config import Settings
from hearth.engine.direct.client import DirectClient, RawResource
from hearth.engine.direct.resources import from_raw
from hearth.engine.router import Engine
from hearth.engine.table.delimited import declared, delimited
from hearth.engine.table.text import has_rows
from hearth.models import ScrapeOptions
from hearth.reading.focus import focused
from tests.support.engine_defaults import SchemeGate

# The shape of an SDMX-CSV export with labels: each code column beside its label column.
_SDMX_CSV = (
    "STRUCTURE,STRUCTURE_ID,ACTION,REF_AREA,Reference area,MEASURE,Measure,"
    "UNIT_MEASURE,Unit of measure,TIME_PERIOD,Time period,OBS_VALUE,Observation value\n"
    "DATAFLOW,EX.LAB:DF_HOURS(1.0),I,DEU,Germany,HW,Hours worked,H_Y,Hours per year,"
    "2023,2023,1338.8,\n"
    "DATAFLOW,EX.LAB:DF_HOURS(1.0),I,MEX,Mexico,HW,Hours worked,H_Y,Hours per year,"
    "2023,2023,2228.3,\n"
    "DATAFLOW,EX.LAB:DF_HOURS(1.0),I,KOR,Korea,HW,Hours worked,H_Y,Hours per year,"
    "2023,2023,1872,\n"
)
_SDMX_TYPE = "application/vnd.sdmx.data+csv; labels=name; version=2; charset=utf-8"
_PAGE_AS_TEXT = (
    "<body><h1>Prices, taxes and fees</h1>\n<p>Rates, as of May, apply to all, or most, "
    "items.</p>\n<p>See the table, below, for each, region.</p>\n</body>\n"
)
_LOG = "".join(
    f"2026-11-30 12:00:{n:02d},{n * 7:03d} INFO hearth.daemon: read {n} pages, {n % 3} "
    f"failed{', retried' * (n % 2)}\n"
    for n in range(40)
)


def _raw(body: str | bytes, mime: str, **headers: str) -> RawResource:
    data = body.encode() if isinstance(body, str) else body
    return RawResource(
        "https://stats.example/rest/data/hours",
        "https://stats.example/rest/data/hours",
        200,
        {"content-type": mime, **headers},
        data,
        datetime.now(UTC),
    )


@pytest.mark.parametrize(
    "mime",
    [_SDMX_TYPE, "text/plain; charset=utf-8", "application/octet-stream", "application/csv"],
)
def test_csv_under_any_media_type_is_a_text_table(mime: str) -> None:
    document = from_raw(_raw(_SDMX_CSV, mime))
    assert document is not None and document.ok and document.content_type == "text"
    assert has_rows(document) and "Korea" in document.markdown


@pytest.mark.parametrize("body", [_PAGE_AS_TEXT, _LOG])
def test_a_page_or_a_log_served_as_text_stays_text(body: str) -> None:
    document = from_raw(_raw(body, "text/plain"))
    assert document is not None and document.ok and document.content_type == "text"
    assert not has_rows(document)
    assert not delimited(body, declared_csv=False)


@pytest.mark.parametrize(
    ("mime", "suffix"), [("image/png; version=1", ".png"), ("application/octet-stream", ".bin")]
)
def test_binary_that_is_not_csv_is_saved_with_its_declared_type(mime: str, suffix: str) -> None:
    body = b"\x00\x00\x00\x1cftypavif\x00\x00\x00\x00" * 20  # No kind hearth reads.
    document = from_raw(_raw(body, mime))
    assert document is not None and document.status == "unsupported"
    assert document.block is not None and document.block.kind == "binary"
    assert document.saved_path is not None
    path = Path(document.saved_path)
    assert path.suffix == suffix and path.read_bytes() == body


def test_a_csv_attachment_name_declares_two_columns() -> None:
    two = "date,rate\n" + "".join(f"2024-01-{d:02d},{d / 10}\n" for d in range(1, 20))
    assert not delimited(two, declared_csv=False)
    assert declared("application/octet-stream", 'attachment; filename="rates.csv"')
    assert delimited(two, declared_csv=True)


@pytest.mark.slow
async def test_query_selects_rows_from_a_csv_at_an_address_without_a_csv_name() -> None:
    url = "https://stats.example/rest/data/hours.txt"
    calls = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, text=_SDMX_CSV, headers={"content-type": _SDMX_TYPE})

    gate = SchemeGate()
    async with Engine(
        Settings(), gate=gate, direct=DirectClient(gate, transport=httpx.MockTransport(respond))
    ) as engine:
        options = ScrapeOptions(fallback=False)
        with focused("Korea Mexico Germany 2023 hours", 2400):
            rows = await engine.scrape(url, options)
        assert rows.ok and rows.meta.get("table_lookup") == "true"
        assert "Rows: 3 matched" in rows.markdown
        for line in ("Germany", "1338.8", "Mexico", "2228.3", "Korea", "1872", "2023"):
            assert line in rows.markdown
        # The whole body is what was cached; a read without a query still shows it.
        whole = await engine.scrape(url, options)
        assert whole.cached and whole.markdown == _SDMX_CSV
        with focused("Korea", 2400):
            korea = await engine.scrape(url, options)
        assert "| Korea |" in korea.markdown and "Germany" not in korea.markdown
    assert calls == 1
