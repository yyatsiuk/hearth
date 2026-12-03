"""A bare 401 from a site's edge is a refusal, not an account page (docs/DESIGN.md 5)."""

from datetime import UTC, datetime

import pytest

from hearth.engine.direct.client import RawResource
from hearth.engine.direct.resources import from_raw
from hearth.engine.document.assemble import from_snapshot
from hearth.engine.http_first.extract import layout_free_snapshot
from hearth.models import Document, ScrapeOptions
from hearth.output.render import render_document

URL = "https://tickets.example-forum.com/event/1C0064"
# The shape of a ticket site's edge refusal: a 401 HTML page that asks the visitor to wait
# while it verifies them, with no form and no authentication scheme (2026-11-26).
EDGE = (
    "<noscript><title>Let's Get Your Identity Verified</title></noscript>"
    "<div class='container'><abuse-component></abuse-component></div>"
)


def read_401(body: str, headers: dict[str, str] | None = None) -> Document:
    raw = RawResource(
        URL,
        URL,
        401,
        {"content-type": "text/html", **(headers or {})},
        body.encode(),
        datetime.now(UTC),
    )
    return from_snapshot(layout_free_snapshot(raw), ScrapeOptions())


def test_a_bare_401_is_a_refusal_that_names_the_full_address() -> None:
    doc = read_401(EDGE)
    assert doc.status == "blocked" and doc.block is not None
    assert doc.block.kind == "http_401"
    assert "not an account page" in doc.block.evidence
    assert "full address" in doc.block.suggestion
    assert "account-specific tool" not in render_document(doc)


@pytest.mark.parametrize(
    ("body", "headers"),
    [
        (
            "<title>Example</title><form><input name='user'>"
            "<input type='password' name='pass'><button>Go</button></form>",
            {},
        ),
        ("<title>Sign in to Example</title><p>Use your account.</p>", {}),
        ("<p>Authorization required.</p>", {"www-authenticate": 'Basic realm="Members"'}),
        ("<html><body></body></html>", {"www-authenticate": 'Bearer realm="api"'}),
    ],
    ids=["password-form", "sign-in-title", "basic-scheme", "bearer-scheme"],
)
def test_a_sign_in_form_or_a_named_scheme_keeps_the_login_wall(
    body: str, headers: dict[str, str]
) -> None:
    doc = read_401(body, headers)
    assert doc.status == "login_wall" and doc.block and doc.block.kind == "login_required"


@pytest.mark.parametrize("content_type", ["application/json", "text/plain"])
def test_a_service_answering_401_still_needs_an_account(content_type: str) -> None:
    # An API's 401 is the service's own answer about credentials, not an edge's refusal.
    raw = RawResource(
        URL,
        URL,
        401,
        {"content-type": content_type},
        b'{"message": "Requires authentication"}',
        datetime.now(UTC),
    )
    doc = from_raw(raw)
    assert doc is not None and doc.status == "login_wall"
