"""The evidence header reports a lexical miss only in the passages actually shown."""

import pytest

from hearth.evidence import render
from hearth.models import SearchResponse, SearchResult
from tests.support.fake_engine import page

QUESTION = "What is the gasket torque?"
URL = "https://example.org/gasket/torque"


@pytest.mark.parametrize("named", [True, False])
def test_report_separate_mentions_without_counting_source_labels_or_link_targets(
    named: bool,
) -> None:
    snippets = ("Gasket torque is 10 Nm.", "")
    results = tuple(
        SearchResult(title="Gasket torque", url=f"{URL}/{i}", snippet=snippet)
        for i, snippet in enumerate(snippets)
    )
    response = SearchResponse(query=QUESTION, results=results)
    docs = (
        page(
            results[0].url,
            text="The gasket uses red rubber. [See manual](https://example.org/torque).",
        ),
        page(results[1].url, text="The torque of the axle depends on the wheel diameter."),
    )
    output = render(response, docs, QUESTION, 1000, named=named)
    assert len(output) <= 1000
    assert "No passage shown" in output.partition("--- evidence")[0]
    assert "red rubber" in output
    good = page(results[0].url, text="## Gasket\n\nThe required torque is 10 Nm.")
    assert "No passage shown" not in render(response, (good, docs[1]), QUESTION, 1000, named=named)


def test_notice_checks_the_visible_excerpt_and_keeps_the_hard_limit() -> None:
    response = SearchResponse(query=QUESTION, results=(SearchResult(title="Field notes", url=URL),))
    detail = "Fibre board and glue. " * 18
    body = "\n\n".join(f"## Part {i}\n\nThe gasket fits. {detail}" for i in range(20))
    output = render(response, (page(URL, text=body),), QUESTION, 1050, named=True)
    assert len(output) <= 1050 and "No passage shown" in output.partition("--- evidence")[0]
    assert "page words omitted" in output


@pytest.mark.parametrize(
    "markdown",
    [
        "A gasket with " + "four bearings. " * 85 + "needs an installation torque of 35 Nm.",
        "## Gasket torque\n\n## Valve\n\nA different section.",
    ],
)
def test_match_in_one_visible_paragraph_or_heading_is_never_reported_missing(markdown: str) -> None:
    response = SearchResponse(query=QUESTION, results=(SearchResult(title="Manual", url=URL),))
    output = render(response, (page(URL, text=markdown),), QUESTION, 5800, named=True)
    assert markdown in output and "No passage shown" not in output
