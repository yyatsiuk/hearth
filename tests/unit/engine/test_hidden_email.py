"""Addresses a hosting service hides from readers without scripts (http_first/hidden_email.py)."""

from datetime import UTC, datetime

import pytest

from hearth.engine import core
from hearth.engine.direct.client import RawResource
from hearth.engine.http_first.extract import read_plain
from hearth.engine.http_first.hidden_email import shown_address
from hearth.models import ScrapeOptions

PROSE = "<p>The harbour master writes down every arrival before the gates are opened.</p>" * 4


def hidden(address: str, key: int = 0x5A) -> str:
    return bytes([key, *(byte ^ key for byte in address.encode())]).hex()


def read(body: str) -> str:
    url = "https://docs.example.org/contact"
    html = f"<main><h1>Harbour</h1>{PROSE}{body}</main>"
    raw = RawResource(
        url, url, 200, {"content-type": "text/html"}, html.encode(), datetime.now(UTC)
    )
    return read_plain(raw, ScrapeOptions()).markdown


@pytest.fixture(params=["python", "rust"], autouse=True)
def reader(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    if request.param == "python":
        monkeypatch.setattr(core, "either", lambda _rust, python: python())


def test_an_address_in_text_and_in_code_reads_as_in_a_browser() -> None:
    code = hidden("gull@harbour.example")
    protected = (
        f'<a href="/cdn-cgi/l/email-protection" class="__cf_email__" data-cfemail="{code}">'
        "[email&#160;protected]</a>"
    )
    text = read(f"<p>Write to {protected}, or call.</p><pre>to = '{protected}'\nsend(to)</pre>")
    assert "Write to gull@harbour.example, or call." in text
    assert "to = 'gull@harbour.example'\nsend(to)" in text
    assert "protected" not in text


def test_a_link_with_a_hidden_address_gets_it_back() -> None:
    code = hidden("pilot@harbour.example", 0x11)
    text = read(
        f'<p>Ask <a href="/cdn-cgi/l/email-protection#{code}">the pilot</a> or <a href='
        f'"/cdn-cgi/l/email-protection#{code}"><span class="__cf_email__" data-cfemail="{code}">'
        "[email&#160;protected]</span></a>.</p>"
    )
    assert "[the pilot](mailto:pilot@harbour.example)" in text
    assert "protected" not in text and text.count("pilot@harbour.example") >= 2


@pytest.mark.parametrize(
    "code", ["", "zz", "5a", "5a5", hidden("no address"), "5affffff00", "é" * 8]
)
def test_a_code_without_an_address_changes_nothing(code: str) -> None:
    assert shown_address(code) is None
    assert "protected" in read(f'<p>Write to <span data-cfemail="{code}">[protected]</span>.</p>')
