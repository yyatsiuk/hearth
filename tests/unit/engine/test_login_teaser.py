"""A teaser that ends in "log in to read more" is a preview; a "Log in" link is only a link.

The case: a handbook page shows its purpose and key takeaways, then one link to a
login page whose text asks the reader to log in to read more. The reply said `ok` with no
warning of any wall, so an agent summarised a teaser as the handbook. Synthetic pages;
nothing reaches the network.
"""

from datetime import UTC, datetime

import pytest

from hearth.engine.document.assemble import from_snapshot
from hearth.engine.http_first.extract import layout_free_snapshot
from hearth.models import Document, ScrapeOptions
from hearth.output.render import render_document
from hearth.raw_resource import RawResource

URL = "https://handbooks.example.com/handbooks/kite-care"
SENTENCE = (
    "The panel reviewed the evidence on kite maintenance and graded each statement "
    "by the strength of the studies behind it. "
)
TEASER = f"<h3>Purpose</h3><p>{SENTENCE * 8}</p><h3>Key Takeaways</h3><p>{SENTENCE * 8}</p>"
HEADER = (
    '<header><a href="/account/login?returnurl=%2Fhandbooks">Log in</a>'
    '<a href="/join">Join</a></header>'
)
SIDE_NAV = '<nav><a href="/account/login">Login Required to Continue</a></nav>'


def _prompt(label: str = "Login to read more") -> str:
    return (
        '<div id="login_msg"><p><a href="/account/login?returnurl=https%3A%2F%2F'
        f'handbooks.example.com%2Fg"><span>{label}</span></a>.</p>'
        '<p><a href="/account/login">Create a free account</a> to access expanded content '
        "and resources.</p></div>"
    )


def _read(body: str, header: str = HEADER) -> Document:
    html = (
        f"<html><head><title>Kite care handbook</title></head><body>{header}{SIDE_NAV}"
        f"<main role='main'><h1>Kite care handbook</h1>{body}</main>"
        "<footer><a href='/login'>Log in to read more</a></footer></body></html>"
    )
    raw = RawResource(
        URL, URL, 200, {"Content-Type": "text/html"}, html.encode(), datetime.now(UTC)
    )
    return from_snapshot(layout_free_snapshot(raw), ScrapeOptions())


def test_a_teaser_ending_in_a_login_prompt_is_a_preview() -> None:
    document = _read(TEASER + _prompt())
    assert document.status == "ok"
    assert "possible_paywall" in document.diagnostics.warnings
    # The reply says so where an agent reads it first.
    assert "PREVIEW ONLY" in render_document(document)


@pytest.mark.parametrize(
    "label",
    [
        "Log in to read more",
        "Sign in to read the full article",
        "Please log in to view the full text.",
        "Log in or register to read more",
        "You must be logged in to read the rest of this article",
        "Sign in to continue reading",
    ],
)
def test_the_usual_wordings_of_the_prompt(label: str) -> None:
    assert "possible_paywall" in _read(TEASER + _prompt(label)).diagnostics.warnings


def test_a_prompt_split_by_its_link_is_still_the_prompt() -> None:
    split = '<p><a href="/account/login">Log in</a> or register to read the full article.</p>'
    assert "possible_paywall" in _read(TEASER + split).diagnostics.warnings


@pytest.mark.parametrize(
    "body",
    [
        # A free page whose masthead carries a login link: the header and the footer in _read.
        TEASER,
        # A login link about something other than the page's own text.
        TEASER + '<p><a href="/account/login">Log in to read more comments</a></p>',
        TEASER + '<p><a href="/account/login">Log in to comment</a></p>',
        TEASER + '<p><a href="/account/login">Sign in to save this handbook</a></p>',
        # An account notice in the page's own prose is not a prompt standing in for the text.
        TEASER + "<p>Members can log in to read more about the registry on the members page.</p>",
    ],
    ids=["header-and-footer-links", "more-comments", "comment", "save", "prose"],
)
def test_pages_with_login_links_are_not_flagged(body: str) -> None:
    assert "possible_paywall" not in _read(body).diagnostics.warnings


def test_a_login_prompt_in_a_sidebar_is_not_the_end_of_the_text() -> None:
    aside = '<aside><a href="/account/login">Log in to read more</a></aside>'
    assert "possible_paywall" not in _read(TEASER + aside).diagnostics.warnings


def test_a_long_page_with_the_prompt_is_a_full_reading() -> None:
    # Complete free pages carry such prompts for their extras; a teaser is short.
    long_body = f"<p>{SENTENCE * 130}</p>" + _prompt()
    assert "possible_paywall" not in _read(long_body).diagnostics.warnings
