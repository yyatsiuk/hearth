"""`publisher's own page` is said only of a page whose publisher the call has identified."""

from datetime import UTC, datetime

import pytest

from hearth.answers.evidence.bodies import likely_own_body, own_body
from hearth.answers.evidence.compose import render
from hearth.models import Document, SearchResponse, SearchResult

QUESTION = "How much do Cobalt Transit weekend tickets cost?"
GUIDE = "https://guide.test/transport"
OPERATOR = "https://cobalttransit.test/tickets"


@pytest.mark.parametrize(
    "title",
    [
        "Independent visitor guide | Weekend tickets",  # a topic after the separator
        "Independent visitor guide | Cobalt Transit",  # a name on a page of someone else's site
        "Independent visitor guide - Cobalt Transit",
    ],
)
def test_a_name_that_ends_a_title_is_a_hint_and_not_an_identification(title: str) -> None:
    assert not own_body(GUIDE, title, QUESTION)


def test_a_title_signature_may_still_rank_a_page_first() -> None:
    assert likely_own_body(GUIDE, "Independent visitor guide | Cobalt Transit", QUESTION)
    assert not likely_own_body(GUIDE, "Independent visitor guide", QUESTION)
    # A one-word signature is often a place, whoever signs.
    assert not likely_own_body(GUIDE, "Independent visitor guide | Cobalt", "Cobalt tickets")


def test_a_title_signature_names_the_publisher_when_the_page_or_its_host_agrees() -> None:
    title = "Weekend tickets | Cobalt Transit Authority"
    question = "How much do Cobalt Transit Authority weekend tickets cost?"
    # The site's own declared name, from the page's markup.
    assert own_body(GUIDE, title, question, site_name="Cobalt Transit Authority")
    assert not own_body(GUIDE, title, question, site_name="Independent Visitor Guide")
    # The host spells the signature.
    assert own_body("https://cobalttransitauthority.test/t", title, question)
    # A government body signs its own pages.
    assert own_body(
        "https://revenue.example.gov/rates", "Rates | Cobalt Transit Authority", question
    )
    # A host that only contains part of the name is someone else's.
    assert not own_body("https://transit-tickets.test/t", title, question)


def _reply(listing_title: str, page: str) -> str:
    urls = (GUIDE, OPERATOR)
    titles = (listing_title, "Cobalt Transit")
    bodies = (
        page,
        "Cobalt Transit weekend tickets cost $93. Tickets include the return journey.",
    )
    response = SearchResponse(
        query=QUESTION,
        results=tuple(SearchResult(url=u, title=t) for u, t in zip(urls, titles, strict=True)),
    )
    now = datetime.now(UTC)
    docs = tuple(
        Document(
            url=url,
            final_url=url,
            tier="direct",
            status="ok",
            title=title,
            markdown=body,
            fetched_at=now,
        )
        for url, title, body in zip(urls, titles, bodies, strict=True)
    )
    return render(response, docs, QUESTION, 4000, page_limit=2)


def _header(reply: str, url: str) -> str:
    lines = reply.splitlines()
    return lines[lines.index(url) - 1]


@pytest.mark.parametrize(
    "title",
    [
        "Independent visitor guide | Weekend tickets",
        "Independent visitor guide | Cobalt Transit",
    ],
)
def test_an_independent_guide_is_not_labelled_the_publishers_own_page(title: str) -> None:
    reply = _reply(
        title,
        "Our review of Cobalt Transit tickets puts the weekend fare at $45. "
        "We are unaffiliated with Cobalt Transit.",
    )
    assert "publisher's own page" not in _header(reply, GUIDE)
    assert "publisher's own page" in _header(reply, OPERATOR)
