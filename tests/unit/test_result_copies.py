"""Results that are the same page are read once; anything that can select content is kept."""

import pytest

from hearth.models import SearchResult
from hearth.search.result_copies import collapse, page_key

PAGE = "https://docs.example.com/concepts/runtime-class/"


@pytest.mark.parametrize(
    "copy",
    [
        PAGE + "?ref=devopscube.com",  # a referring host (site question k8s-d1)
        PAGE + "?trk=public_post_comment-text",  # LinkedIn's click tag (k8s-d3)
        PAGE + "?source=post_page---------------------------",  # Medium's outbound mark
        PAGE + "?utm_source=news&utm_medium=email",
        PAGE + "?fbclid=abc&gclid=def",
        PAGE + "#overview",
        "http://docs.example.com/concepts/runtime-class",  # scheme and trailing slash
        "https://docs.example.com/concepts/runtime-class.md",  # the Markdown twin
        PAGE + "index.html",
        PAGE + "index.md",
    ],
)
def test_the_same_page_under_another_address_is_a_copy(copy: str) -> None:
    assert page_key(copy) == page_key(PAGE)


@pytest.mark.parametrize(
    "other",
    [
        PAGE + "?ref=main",  # a branch on a code host selects content
        PAGE + "?ref=v1.2.3",
        PAGE + "?in=vault%2Fpolicies",  # a tutorial's collection
        PAGE + "?amp=",
        PAGE + "?source=api",
        PAGE + "?page=2",
        "https://docs.example.com/concepts/runtime-class.html",  # may be another page
        "https://docs.example.com/v2/concepts/runtime-class/",
        "https://other.example.com/concepts/runtime-class/",
        "https://docs.example.com/Concepts/runtime-class/",
    ],
)
def test_an_address_that_can_select_other_content_is_another_page(other: str) -> None:
    assert page_key(other) != page_key(PAGE)


def test_collapse_keeps_the_first_of_each_page_and_moves_the_rest_up() -> None:
    urls = [
        PAGE,
        "https://docs.example.com/blog/kyaml/",
        PAGE + "?ref=devopscube.com",
        "https://docs.example.com/blog/kyaml/?trk=public_post_comment-text",
        PAGE + "?ref=adversariallogic.com",
        "https://docs.example.com/reference/encodings/",
        "https://docs.example.com/reference/encodings.md",
        "https://docs.example.com/tasks/",
    ]
    kept = collapse(tuple(SearchResult(title=str(i), url=url) for i, url in enumerate(urls)))
    assert [r.url for r in kept] == [urls[0], urls[1], urls[5], urls[7]]


def test_an_invalid_address_is_only_itself() -> None:
    bad = "https://[not-an-address/page"
    assert page_key(bad) != page_key(PAGE) and page_key(bad) == page_key(bad)
