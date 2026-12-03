"""Focused reads of records printed as a single plain-text fence."""

import pytest

from hearth.answers.evidence.compose import render
from hearth.answers.passages.history import History, remember
from hearth.answers.passages.select import select, selection
from hearth.models import SearchResponse, SearchResult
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
    assert "[… 6 words skipped …]" in result.text
    assert result.shown_words == len((header + " " + rows[28] + " " + rows[30]).split())
    assert len(result.text) <= 245


def test_evidence_can_quote_a_short_field_in_an_oversized_fence() -> None:
    doc = page("urn:record:survey", text=RECORD.replace(NOISE, NOISE * 3))
    response = SearchResponse(query="", results=(SearchResult(url=doc.url, title="Log"),))
    reply = render(response, (doc,), "What is the case BAY-42-071?", 1000)
    assert HEADER in reply and len(reply) <= 1000


@pytest.mark.parametrize("separator", ["\n", "\n\n"])
def test_printed_caption_and_spaced_rows_keep_the_actual_column_labels(separator: str) -> None:
    header = "Sample       Weight"
    rows = [f"Tray {i:02}      {11 + i} kg" for i in range(25)]
    body = "Weighing log\n" + header + separator + separator.join(rows)
    result = select(f"```\n{body}\n```", "Tray 24", 110)
    assert rows[-1] in result.text and header in result.text


def test_internal_heading_keeps_its_opening_paragraph() -> None:
    intro = "The boats stayed in the harbor until noon."
    heading = "Wind observations"
    observation = "The vane turned north during the afternoon."
    body = "\n\n".join([intro] * 10 + [heading, observation] + [intro] * 10)
    result = select(f"```\n{body}\n```", heading, 120)
    assert f"{heading}\n\n{observation}" in result.text


def test_identifier_punctuation_is_searchable_even_when_each_part_is_one_character() -> None:
    entry = "Line A/2\nSilt: 50 g"
    body = "\n\n".join([NOISE] * 9 + [entry] + [NOISE] * 9)
    assert entry in select(f"```\n{body}\n```", "A/2", 95).text


def test_long_row_keeps_its_match_and_header_within_budget() -> None:
    label = "Shift       Notes"
    note = "Tide was high but the instruments were still dry. "
    body = "\n".join([label, "Morning     Clear", "Noon        " + note * 10 + "Heron landed."])
    result = select(f"```\n{body}\n```", "heron", 120)
    assert label in result.text and "Heron landed." in result.text and len(result.text) <= 120


def test_evidence_has_room_for_its_receipt_and_a_match_on_an_unwrapped_line() -> None:
    sentence = "The crew crossed the sand spit on their way to the shore."
    target = "By the reef the crew saw a spotted tern."
    body = " ".join([sentence] * 15 + [target] + [sentence] * 35)
    doc = page("urn:record:survey", text=f"```\n{body}\n```")
    response = SearchResponse(query="", results=(SearchResult(url=doc.url, title="Log"),))
    reply = render(response, (doc,), "spotted tern", 1000)
    assert target in reply and len(reply) <= 1000


def test_fenced_match_competes_with_an_incidental_markdown_table() -> None:
    table = "| Stone | Boxes |\n| --- | --- |\n| Shale | 4 |\n| Slate | 3 |"
    finding = "Shale cracked after the specimen dried."
    text = table + "\n\n```\n" + (NOISE + "\n\n") * 12 + finding + "\n```"
    assert finding in select(text, "shale cracked", 125).text


def test_a_reopened_fence_and_an_original_fence_deduplicate_as_one_passage() -> None:
    seen: History = {}
    result = selection(RECORD, "BAY-42-071", 240, seen=seen)
    remember(seen, result.visible, "first")
    repeated = selection(f"~~~~\n{HEADER}\n~~~~", "BAY-42-071", 240, seen=seen)
    assert repeated.excerpt.text == "" and repeated.earlier == ("first",)


def test_late_numbered_list_item_carries_its_heading() -> None:
    heading = "Specimen inventory"
    items = [f"{n}. Reed bundle" for n in range(1, 28)] + ["28. Willow bark"]
    result = select("```\n" + "\n".join([heading, *items]) + "\n```", "Willow bark", 90)
    assert heading in result.text and items[-1] in result.text


def test_a_row_of_symbols_does_not_become_a_column_heading() -> None:
    entries = [f"%{n:02}     Indicator {n}" for n in range(30)] + ["%99     Battery depleted"]
    result = select("```\n" + "\n".join(entries) + "\n```", "Battery depleted", 120)
    assert entries[-1] in result.text and entries[0] not in result.text


TIDES = "Tide readings resume when the northern channel reopens to small craft."


def test_a_reference_with_a_topic_returns_its_lines_and_then_the_topic() -> None:
    record = RECORD.replace(HEADER, HEADER + "\n\n" + TIDES + "\n\n" + NOISE)
    both = select(record, "BAY-42-071 tide readings resume", 600)
    assert HEADER in both.text and TIDES in both.text
    assert both.text.index(HEADER) < both.text.index(TIDES) and len(both.text) <= 600
    # The reference alone stays short: fragments of it elsewhere are not a second topic.
    alone = select(record, "BAY-42-071", 600)
    assert HEADER in alone.text and NOISE not in alone.text and TIDES not in alone.text
