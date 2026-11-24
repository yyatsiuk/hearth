"""Focused reads of records printed as a single plain-text fence."""

import pytest

from hearth.evidence import render
from hearth.models import SearchResponse, SearchResult
from hearth.passages import select
from tests.support.fake_engine import page

HEADER = (
    "MARSH SURVEY\n\nPart 48\n\n[Case No. BAY-42-071]\nRef 622-JX\n\n"
    "ACTION: Sampling suspended\nDATES: Late summer"
)
NOISE = "The surveyors recorded BAY-42-0719 and 622-JX3 on their earlier forms."
RECORD = "# Log\n\n~~~~\n" + (NOISE + "\n\n") * 7 + HEADER + "\n\n" + NOISE + "\n~~~~"


@pytest.mark.parametrize(
    "query", ["BAY-42-071", "[Case No. BAY-42-071]", "622-JX", "DATES:", "Part 48 case number"]
)
def test_header_lines_compete_with_fragment_matches_as_a_group(query: str) -> None:
    result = select(RECORD, query, 240)
    assert result.matched and HEADER in result.text
    assert NOISE not in result.text.partition(HEADER)[0]
    assert len(result.text) <= 240


def test_late_rows_keep_the_column_names_alignment_and_source_word_count() -> None:
    header = "Location       Rainfall   Snowfall"
    rows = [f"Zone {i:02}        {100 + i} mm     {i} mm" for i in range(32)]
    body = "\n".join([header, "-" * len(header), *rows])
    result = select(f"```\n{body}\n```", "Zone 28 Zone 30", 245)
    assert header in result.text
    assert rows[28] in result.text and rows[30] in result.text
    assert "words skipped" in result.text
    assert len(result.text) <= 245


def test_evidence_can_quote_a_short_field_in_an_oversized_fence() -> None:
    doc = page("https://example.org/record", text=RECORD.replace(NOISE, NOISE * 3))
    response = SearchResponse(query="", results=(SearchResult(url=doc.url, title="Log"),))
    reply = render(response, (doc,), "What is the case BAY-42-071?", 1000)
    assert HEADER in reply and len(reply) <= 1000
