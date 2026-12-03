import time
from datetime import UTC, datetime

import httpx
import pytest

from hearth.engine.direct.api_data import _typed_document
from hearth.engine.direct.client import DirectClient, RawResource
from hearth.engine.direct.public_html_http import read_response
from hearth.engine.direct.resources import from_raw
from hearth.models import ScrapeOptions
from hearth.output.document import render_document
from tests.support.engine_defaults import SchemeGate


@pytest.mark.parametrize(
    ("mime", "body", "expected"),
    [
        (
            "application/json",
            b'{"error":{"code":"NONE"},"message":"No matching records"}',
            "No matching records",
        ),
        (
            "application/problem+json; charset=utf-8",
            b'{"title":"Unknown collection"}',
            "Unknown collection",
        ),
        (
            "application/problem+json",
            b'{"title":"Missing","detail":"Unknown record ID"}',
            "Unknown record ID",
        ),
        ("application/json", b'{"title":"Collection catalog","error":{"code":"NONE"}}', None),
    ],
)
def test_json_error_fields_keep_specific_explanations(
    mime: str, body: bytes, expected: str | None
) -> None:
    url = "https://api.example.test/catalog.json"
    doc = from_raw(RawResource(url, url, 404, {"content-type": mime}, body, datetime.now(UTC)))
    assert doc and doc.status == "not_found" and doc.block
    assert doc.block.evidence == ("JSON response: " + expected if expected else "HTTP 404")


@pytest.mark.parametrize("reader", ["direct", "public", "api"])
async def test_json_404_reports_the_services_message(reader: str) -> None:
    sentence = "No records match those filters."
    response = httpx.Response(
        404, json={"error": {"message": sentence + " detail" * 100}, "debug": "internal trace"}
    )
    async with DirectClient(
        SchemeGate(),
        transport=httpx.MockTransport(lambda _: response),
        public_html=reader != "direct",
        data_only=reader == "api",
    ) as client:
        raw = await client.fetch("https://api.example.test/records", timeout=1)
    if reader == "api":
        doc = await _typed_document(raw, ScrapeOptions(), time.monotonic() + 1)
    elif reader == "public":
        doc = read_response(raw, ScrapeOptions())
    else:
        doc = from_raw(raw)
    assert doc and doc.status == "not_found" and doc.http_status == 404 and not doc.markdown
    reply = render_document(doc)
    assert sentence in reply and "internal trace" not in reply and "Check the URL" not in reply
    assert doc.block and len(doc.block.evidence) < 500


@pytest.mark.parametrize(
    ("content_type", "body"),
    [
        ("text/html", b"<p>No records match</p>"),
        ("application/json", b'{"records":[]}'),
        ("application/json", b'{"error": broken'),
        ("application/json", b'{"message":"' + b"x" * 9000 + b'"}'),
    ],
)
async def test_unexplained_404_keeps_the_ordinary_reader(content_type: str, body: bytes) -> None:
    response = httpx.Response(404, headers={"content-type": content_type}, content=body)
    async with DirectClient(
        SchemeGate(), transport=httpx.MockTransport(lambda _: response), data_only=True
    ) as client:
        raw = await client.fetch_data("https://api.example.test/records", timeout=1)
    assert await _typed_document(raw, ScrapeOptions(), time.monotonic() + 1) is None
    regular = read_response(raw, ScrapeOptions())
    assert regular and regular.block and regular.block.evidence == "HTTP 404"


async def test_rate_limit_on_json_404_keeps_precedence_over_its_message() -> None:
    response = httpx.Response(404, headers={"retry-after": "30"}, json={"message": "No matches"})
    async with DirectClient(
        SchemeGate(), transport=httpx.MockTransport(lambda _: response), data_only=True
    ) as client:
        raw = await client.fetch_data("https://api.example.test/records", timeout=1)
    doc = await _typed_document(raw, ScrapeOptions(), time.monotonic() + 1)
    assert doc and doc.status == "blocked" and doc.block and doc.block.kind == "rate_limited"
    assert not raw.body and "No matches" not in render_document(doc)


_COUNTED = b'{"Count":0,"Message":"Results returned successfully","results":[]}'


@pytest.mark.parametrize(
    ("body", "said"),
    [
        (b"", " with an empty body"),
        (_COUNTED, ". JSON body: " + _COUNTED.decode()),
        (b'{"error":{"message":"Unknown model"}}', ". JSON response: Unknown model"),
    ],
)
def test_api_error_names_status_address_and_body(body: bytes, said: str) -> None:
    # A 400 whose body counted zero records used to read only "HTTP 400".
    url = "https://api.example.test/recalls?make=example&model=one&modelYear=2009"
    raw = RawResource(url, url, 400, {"content-type": "application/json"}, body, datetime.now(UTC))
    doc = from_raw(raw)
    assert doc and doc.status == "error" and doc.block
    assert doc.block.evidence == f"HTTP 400 from {url}{said}"
    assert f"Evidence: HTTP 400 from {url}{said}" in render_document(doc)


def test_an_unknown_column_says_how_to_see_the_columns() -> None:
    # Austin's permits answered "No such column: issued_date" and listed none (2026-11-26).
    url = "https://data.example.gov/resource/abcd-1234.json?$select=issued_date&$limit=3"
    body = (
        b'{"message":"Query coordinator error: query.soql.no-such-column; No such column: '
        b'issued_date; position: Map(row -> 1)","errorCode":"query.soql.no-such-column"}'
    )
    raw = RawResource(url, url, 400, {"content-type": "application/json"}, body, datetime.now(UTC))
    doc = from_raw(raw)
    assert doc and doc.block and doc.block.kind == "http_error"
    step = doc.block.suggestion
    assert "https://data.example.gov/resource/abcd-1234.json?$limit=1" in step
    assert "column names" in step and "issued_date" in step
