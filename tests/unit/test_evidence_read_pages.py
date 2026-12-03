"""A reply never leaves out every page it read for want of an amount (evidence.render)."""

from hearth.answers.evidence.compose import render
from hearth.answers.evidence.values import amount_request
from hearth.models import SearchResponse, SearchResult
from tests.support.fake_engine import page

FEE_QUESTION = "What fee does the county clerk charge for a certified copy of a marriage record?"
PROSE = (
    "The county clerk issues certified copies of marriage records to either spouse. "
    "Requests are made in person or by mail with a signed application and identification."
)


def response(question: str) -> SearchResponse:
    return SearchResponse(
        query=question,
        results=(
            SearchResult(
                title="Marriage records · County clerk", url="https://clerk.example.gov/marriage"
            ),
            SearchResult(title="Certified copies", url="https://clerk.example.gov/copies"),
            SearchResult(
                title="Records fees blog",
                url="https://blog.example.com/fees",
                snippet="Some offices charge $20 for an uncertified search of older records.",
            ),
        ),
    )


def test_read_pages_are_shown_when_none_states_the_requested_amount() -> None:
    question = FEE_QUESTION
    docs = (
        page("https://clerk.example.gov/marriage", text=PROSE),
        page(
            "https://clerk.example.gov/copies", text=PROSE.replace("either spouse", "the parties")
        ),
    )
    reply = render(response(question), docs, question, 4000)
    assert "issues certified copies of marriage records" in reply
    # The read pages, in rank order, before a listing shown only by its snippet.
    first, second = reply.find("[1] "), reply.find("[2] ")
    assert 0 <= first < second
    snippet = reply.find("Snippet: Some offices charge $20")
    assert snippet < 0 or second < snippet


def test_a_page_that_states_the_amount_still_wins_the_reply() -> None:
    question = FEE_QUESTION
    docs = (
        page("https://clerk.example.gov/marriage", text=PROSE),
        page(
            "https://clerk.example.gov/copies",
            text="A certified copy of a marriage record costs $15 per copy.",
        ),
    )
    reply = render(response(question), docs, question, 4000)
    assert "$15 per copy" in reply
    assert "issues certified copies of marriage records" not in reply


def test_a_price_index_is_not_a_money_question() -> None:
    assert amount_request("latest PCE price index year over year") is None
    assert amount_request("What did the consumer price index do in October?") is None
    assert amount_request("What is the price of the Pro plan per month?") == "money"


def test_a_search_app_that_searched_nothing_is_not_quoted_as_an_answer() -> None:
    # A store locator read before any search says "no results"; that is no answer
    # (engine/document/empty_app.py: Walgreens and CVS locators, 2026-11-26).
    question = "Which pharmacies in the county are open 24 hours?"
    listing = SearchResponse(
        query=question,
        results=(
            SearchResult(title="Store locator", url="https://shop.example.com/storelocator"),
            SearchResult(title="County pharmacies", url="https://county.example.gov/pharmacies"),
        ),
    )
    locator = page(
        "https://shop.example.com/storelocator",
        text="No locations within 50 miles match your search for 24 hour pharmacies.",
    )
    locator = locator.model_copy(
        update={
            "diagnostics": locator.diagnostics.model_copy(
                update={"warnings": ("empty_search_app",)}
            )
        }
    )
    county = page(
        "https://county.example.gov/pharmacies",
        text="Two pharmacies in the county are open 24 hours: Main Street and Harbor Road.",
    )
    reply = render(listing, (locator, county), question, 4000)
    assert "No locations within 50 miles" not in reply
    assert "Main Street and Harbor Road" in reply
    assert "1 page read" in reply and "search app, nothing searched" in reply
