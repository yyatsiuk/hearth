from datetime import UTC, datetime

import pytest

from hearth.engine.direct.client import RawResource
from hearth.engine.direct.resources import from_raw

_URL = "https://example.org/resource"


@pytest.mark.parametrize("mime", ["text/html", "text/plain; charset=UTF-8", "application/json"])
def test_empty_successful_response_reports_the_received_status(mime: str) -> None:
    raw = RawResource(_URL, _URL, 200, {"content-type": mime}, b"", datetime.now(UTC))
    doc = from_raw(raw)
    assert doc and doc.http_status == 200 and doc.block and doc.block.kind == "empty_body"
    assert "empty body" in doc.block.evidence


def test_plain_text_example_that_begins_with_html_is_read_verbatim() -> None:
    body = b"<!DOCTYPE html><html><b>Example document</b></html>"
    raw = RawResource(_URL, _URL, 200, {"content-type": "text/plain"}, body, datetime.now(UTC))
    doc = from_raw(raw)
    assert doc and doc.ok and doc.content_type == "text" and doc.markdown == body.decode()
    html = RawResource(_URL, _URL, 200, {"content-type": "text/html"}, body, datetime.now(UTC))
    assert from_raw(html) is None  # an ordinary HTML page still gets a navigation


def test_an_empty_http_refusal_keeps_its_own_status() -> None:
    raw = RawResource(_URL, _URL, 404, {"content-type": "text/html"}, b"", datetime.now(UTC))
    doc = from_raw(raw)
    assert doc and doc.status == "not_found"
