"""Two addresses are one page only when nothing in them can select other content."""

import pytest

from hearth.models import SearchResult
from hearth.search.result_copies import LeftOut, collapse, collapse_noted, copy_key, request_key

PAGE = "https://docs.example.com/concepts/runtime-class/"
TRIP = "https://trips.example.com/trip.txt"


def listed(*urls: str) -> tuple[SearchResult, ...]:
    return tuple(SearchResult(title=str(i), url=url) for i, url in enumerate(urls))


def test_the_order_of_a_repeated_parameter_selects_a_page() -> None:
    reno, boise = TRIP + "?stop=Reno&stop=Boise", TRIP + "?stop=Boise&stop=Reno"
    assert copy_key(reno) != copy_key(boise)
    assert [r.url for r in collapse(listed(reno, boise))] == [reno, boise]
    # Only a parameter's own values are ordered: different parameters have no order.
    assert copy_key(PAGE + "?a=1&b=2") == copy_key(PAGE + "?b=2&a=1&fbclid=z")
    assert copy_key(TRIP + "?stop=A&stop=B&x=1") == copy_key(TRIP + "?x=1&stop=A&stop=B")


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (TRIP, TRIP + ".md"),  # a file beside its Markdown rendering: two files
        ("https://docs.example.com/v1.2/api-1.2", "https://docs.example.com/v1.2/api-1.2.md"),
    ],
)
def test_a_markdown_suffix_after_a_file_extension_names_another_file(
    first: str, second: str
) -> None:
    assert copy_key(first) != copy_key(second)
    assert len(collapse(listed(first, second))) == 2


def test_a_documentation_pages_markdown_twin_is_still_a_copy_and_is_named_when_left_out() -> None:
    twin = "https://docs.example.com/concepts/runtime-class.md"
    index = PAGE + "index.html"
    assert copy_key(twin) == copy_key(PAGE) == copy_key(index)
    kept, left = collapse_noted(listed(PAGE, twin, index))
    assert [r.url for r in kept] == [PAGE]
    assert left == (LeftOut(twin, PAGE), LeftOut(index, PAGE))


def test_a_copy_that_is_the_same_request_is_not_named() -> None:
    kept, left = collapse_noted(listed(PAGE, PAGE + "?utm_source=feed", PAGE + "?fbclid=x"))
    assert len(kept) == 1 and left == ()


def test_what_each_copy_was_left_out_for_is_the_result_it_matched() -> None:
    other = "https://docs.example.com/tasks/"
    kept, left = collapse_noted(
        listed(other, PAGE, other + "?ref=devopscube.com", PAGE + "index.md")
    )
    assert [r.url for r in kept] == [other, PAGE]
    assert left == (
        LeftOut(other + "?ref=devopscube.com", other),
        LeftOut(PAGE + "index.md", PAGE),
    )


@pytest.mark.parametrize(
    ("same", "other"),
    [
        (PAGE, PAGE + "?utm_source=x&utm_medium=y"),
        (PAGE, PAGE + "?gclid=1&fbclid=2&mc_cid=3&mc_eid=4"),
        ("https://Docs.Example.com:443/a", "https://docs.example.com/a"),
        ("HTTPS://docs.example.com/a#", "https://docs.example.com/a"),
    ],
)
def test_addresses_that_ask_a_server_for_the_same_thing(same: str, other: str) -> None:
    assert request_key(same) == request_key(other)


@pytest.mark.parametrize(
    "other",
    [
        TRIP + "?b=2&a=1",  # a server reads the fields in the order it was sent
        TRIP + "?a=1&b=2&a=3",
        TRIP + ".md",
        TRIP + "/",
        TRIP.replace("https", "http"),
        TRIP + "?ref=devopscube.com",
        TRIP + "#/north",
        TRIP + "#overview",
    ],
)
def test_an_address_that_can_ask_for_something_else_is_another_request(other: str) -> None:
    assert request_key(other) != request_key(TRIP + "?a=1&b=2")
    assert request_key(other) != request_key(TRIP)


def test_an_address_that_cannot_be_read_as_a_request_is_only_itself() -> None:
    bad = "https://[not-an-address/page"
    assert request_key(bad) == request_key(bad) != request_key(PAGE)
