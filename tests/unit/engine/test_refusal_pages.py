"""A page that only refuses, served with HTTP 200, is blocked and not a page that was read."""

from datetime import UTC, datetime

import pytest

from hearth.connected_browser.after_check import refused_here
from hearth.engine.archive import routes
from hearth.engine.detect import detect
from hearth.engine.direct.client import RawResource
from hearth.engine.direct.static_html import read_html
from hearth.models import Document, ScrapeOptions

URL = "https://shop.example/blue-garden-chair"
HTML = {"content-type": "text/html"}

REFUSALS = {
    "edge": (
        "Access Denied",
        "Access Denied\nYou don't have permission to access "
        '"http://shop.example/blue-garden-chair" on this server.\n'
        "Reference #18.5d3f1002.1700000000.1a2b3c",
    ),
    "server_default": ("403 Forbidden", "403 Forbidden\nnginx/1.24.0"),
    "server_long": (
        "403 - Forbidden: Access is denied.",
        "Server Error\n403 - Forbidden: Access is denied.\nYou do not have permission to view "
        "this directory or page using the credentials that you supplied.",
    ),
    "firewall": (
        "Request Blocked",
        "Request blocked\nYour request has been blocked for security reasons.\n"
        "If you believe this is a mistake, please contact the site administrator.\n"
        "Request ID: 7f3a9c21-44de",
    ),
    "sorry": (
        "Sorry, you have been blocked",
        "Sorry, you have been blocked\nYou are unable to access this site.\n"
        "Your IP address: 203.0.113.9",
    ),
    "site_name_title": (
        "Access Denied | Lantern Goods",
        "Access to this page has been denied.\nGo back to the homepage",
    ),
    "heading_only_names_it": (
        "Lantern Goods",
        "Access Restricted\nThis website has restricted your access.\nError 403",
    ),
}

GENUINE = {
    "documentation": (
        "403 Forbidden",
        "403 Forbidden\nThe server understood the request but refuses to authorize it.\n"
        "A client should not repeat the request with the same credentials.",
    ),
    "documentation_second_person": (
        "Access denied",
        "Access denied\nThis error means you do not have permission to open the folder.\n"
        "Ask the folder owner to add your account, then sign in again.",
    ),
    "dictionary": (
        "Forbidden",
        "Forbidden\nadjective\nNot allowed; banned by a rule or an authority.",
    ),
    "status_table": (
        "403 Forbidden",
        "403 Forbidden\nClass: client error\nDefined in: the HTTP semantics specification",
    ),
    "forum_question": (
        "Access denied",
        "Access denied\nI get this when my script writes to the shared drive. "
        "Any idea what permission I need?\nAsked today, 0 answers",
    ),
    "short_answer": (
        "Request blocked",
        "Request blocked\nRestarting the router fixed it for me.",
    ),
    "other_content": (
        "Access Restricted",
        "Access Restricted\nThe north wing of the museum is closed to visitors on Mondays.\n"
        "Tickets for the south wing are sold at the desk.",
    ),
    "plain_title": (
        "Blue garden chair",
        "Blue garden chair\nYou do not have permission to resell this design.",
    ),
}


@pytest.mark.parametrize("name", REFUSALS)
@pytest.mark.parametrize("status", [200, None])
def test_a_page_that_only_refuses_is_blocked(name: str, status: int | None) -> None:
    title, text = REFUSALS[name]
    verdict = detect(status, HTML, URL, title, text, "", rendered=True, requested_url=URL)
    assert verdict.status == "blocked"
    assert verdict.block is not None and verdict.block.kind == "refusal_page"
    assert "says" in verdict.block.evidence


@pytest.mark.parametrize("name", GENUINE)
def test_a_short_genuine_page_stays_ok(name: str) -> None:
    title, text = GENUINE[name]
    verdict = detect(200, HTML, URL, title, text, "", rendered=True, requested_url=URL)
    assert verdict.status == "ok"


def test_a_long_page_that_opens_with_a_refusal_stays_ok() -> None:
    text = "Access Denied\n" + "You cannot access this page without the key. " * 12
    assert detect(200, HTML, URL, "Access Denied", text, "", rendered=True).status == "ok"


def test_the_plain_request_reports_the_same_refusal() -> None:
    title, text = REFUSALS["edge"]
    body = "".join(f"<p>{line}</p>" for line in text.splitlines()[1:])
    html = f"<html><head><title>{title}</title></head><body><h1>{title}</h1>{body}</body></html>"
    raw = RawResource(URL, URL, 200, HTML, html.encode(), datetime.now(UTC))
    document = read_html(raw, ScrapeOptions())
    assert document is not None and document.status == "blocked"
    assert document.block is not None and document.block.kind == "refusal_page"


def test_the_rescue_starts_as_after_a_403() -> None:
    title, text = REFUSALS["edge"]
    verdict = detect(200, HTML, URL, title, text, "", rendered=True)
    document = Document(
        url=URL,
        final_url=URL,
        status=verdict.status,
        block=verdict.block,
        http_status=200,
        tier="browser",
        fetched_at=datetime.now(UTC),
    )
    assert refused_here(document) == "refused"  # the person's own Chrome
    assert routes.only_a_copy_answers(document)  # a labelled copy
    assert routes.original_state(document) == "is blocked (refusal_page)"
