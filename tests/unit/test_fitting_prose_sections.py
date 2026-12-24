"""A multi-topic guide can fit in a reply and still have a much closer answer."""

import json
import shlex

import pytest

from hearth.answers.passages.select import select
from hearth.models import Document
from hearth.output.document import render_document
from hearth.tools.caller import replying
from hearth.tools.requests import ScrapeRequest
from tests.support.fake_engine import page
from tests.support.passages_only import passages_only
from tests.support.reply_service import installed_replies
from tests.unit.test_read_continuations import invoke

QUERY = "copper sleeve alignment"
BACKGROUND = (
    "The technician records each inspection in the maintenance ledger before the "
    "assembly leaves the station. "
)


def guide(weak: str) -> str:
    return f"""# Workshop manual

## Assembly

Check the copper sleeve alignment before tightening the collar.

This second paragraph gives the angle, thirty degrees.

### Illustration notes

Use the diagram on the reverse for the final position.

## Repair

The copper sleeve alignment after repair uses the same gauge.

## Storage

{weak} {BACKGROUND * 8}

## Handling

{weak} {BACKGROUND * 8}

## Shipping

{weak} {BACKGROUND * 8}
"""


def test_fitting_prose_returns_complete_strong_sections_and_counts_other_matches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    passages_only(monkeypatch)
    manual = guide("The copper and sleeve are shipped in separate crates.")
    doc = page("https://example.org/manual", text=manual)
    for surface in ("cli", "mcp"):
        with replying(surface, "scrape"):
            text = render_document(doc, query=QUERY)
        assert "thirty degrees" in text and "reverse for the final position" in text
        assert "after repair uses the same gauge" in text
        assert "maintenance ledger" not in text
        assert "3 more matching sections" in text
        assert ("--section" if surface == "cli" else "section=") in text


def test_equally_good_matches_and_simple_queries_keep_the_fitting_guide() -> None:
    manual = guide("The copper sleeve alignment must be checked in the crate.")
    assert select(manual, QUERY, 30_000).text == manual
    assert select(manual, "sleeve", 30_000).text == manual


def test_distinct_part_of_question_in_intro_survives_without_all_sibling_sections() -> None:
    manual = guide("The copper sleeve travels in crates.").replace(
        "# Workshop manual\n",
        "# Workshop manual\n\nFour years of warranty cover the copper joint.\n",
    )
    excerpt = select(manual, QUERY + " warranty", 30_000)
    assert "Four years of warranty" in excerpt.text and "thirty degrees" in excerpt.text
    assert "maintenance ledger" not in excerpt.text


def test_grouped_directory_of_links_keeps_its_other_entries() -> None:
    manual = "\n\n".join(
        f"## Volume {i}\n\n"
        + "\n".join(f"- [{label} part {j}](https://example.org/archive/{i}/{j})" for j in range(20))
        for i, label in enumerate((QUERY, "copper sleeve", "copper"))
    )
    assert select(manual, QUERY + " supply", 30_000).text == manual


@pytest.mark.parametrize("source", ["cli", "mcp"])
async def test_explicit_full_request_preserves_the_fitting_page_with_a_query(
    monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    url = "https://example.org/manual"
    manual = guide("The copper sleeve travels in crates.")

    async def scrape(request: ScrapeRequest) -> Document:
        assert request.options.mode == "full"
        return page(url, text=manual)

    installed_replies(monkeypatch, scrape=scrape)
    cli = shlex.join(["hearth", "scrape", url, "--full", "--no-fallback", "--query", QUERY])
    mcp = "scrape " + json.dumps({"url": url, "mode": "full", "query": QUERY, "fallback": False})
    text = await invoke(cli if source == "cli" else mcp)
    assert manual.rstrip() in text


def test_independent_requests_without_a_shared_topic_keep_the_whole_guide() -> None:
    manual = (
        guide("The copper sleeve travels in crates.")
        + "\n## Warranty\n\nKeep the invoice for your warranty.\n"
    )
    assert select(manual, QUERY + " warranty", 30_000).text == manual
