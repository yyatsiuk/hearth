"""A multi-topic guide can fit in a reply and still have a much closer answer."""

import json
import shlex

import pytest

from hearth.caller import replying
from hearth.daemon.schemas import ScrapeRequest
from hearth.document_output import render_document
from hearth.models import Document
from hearth.passages import select
from tests.support.fake_engine import page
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


def test_fitting_prose_returns_the_answer_and_counts_other_matches() -> None:
    manual = guide("The copper and sleeve are shipped in separate crates.")
    doc = page("https://example.org/manual", text=manual)
    for surface in ("cli", "mcp"):
        with replying(surface, "scrape"):
            text = render_document(doc, query=QUERY)
        assert "thirty degrees" in text
        assert "after repair uses the same gauge" not in text
        assert "maintenance ledger" not in text
        assert "4 more matching sections" in text
        assert ("--section" if surface == "cli" else "section=") in text


def test_equally_good_matches_and_simple_queries_keep_one_answer() -> None:
    manual = guide("The copper sleeve alignment must be checked in the crate.")
    for query in (QUERY, "sleeve"):
        excerpt = select(manual, query, 30_000)
        assert (
            "copper sleeve alignment" in excerpt.text and "maintenance ledger" not in excerpt.text
        )
        assert excerpt.more_sections == 4


def test_distinct_part_of_question_in_intro_survives_without_all_sibling_sections() -> None:
    manual = guide("The copper sleeve travels in crates.").replace(
        "# Workshop manual\n",
        "# Workshop manual\n\nFour years of warranty cover the copper joint.\n",
    )
    excerpt = select(manual, QUERY + " warranty", 30_000)
    assert "Four years of warranty" in excerpt.text and "thirty degrees" in excerpt.text
    assert "maintenance ledger" not in excerpt.text


def test_grouped_directory_of_links_offers_the_other_entries_by_section() -> None:
    manual = "\n\n".join(
        f"## Volume {i}\n\n"
        + "\n".join(f"- [{label} part {j}](https://example.org/archive/{i}/{j})" for j in range(20))
        for i, label in enumerate((QUERY, "copper sleeve", "copper"))
    )
    excerpt = select(manual, QUERY + " supply", 30_000)
    assert QUERY in excerpt.text and len(excerpt.text) < len(manual)
    assert excerpt.more_sections >= 1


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


def test_independent_requests_without_a_shared_topic_get_both_passages() -> None:
    manual = (
        guide("The copper sleeve travels in crates.")
        + "\n## Warranty\n\nKeep the invoice for your warranty.\n"
    )
    text = select(manual, QUERY + " warranty", 30_000).text
    assert "copper sleeve alignment" in text and "invoice for your warranty" in text
    assert "maintenance ledger" not in text
