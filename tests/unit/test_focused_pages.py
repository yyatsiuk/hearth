"""A focused reply never shrinks a page that was read to a few labels or to nothing."""

from datetime import UTC, datetime

from hearth.batch_output import render_batch
from hearth.engine.documents import stats
from hearth.models import Document
from hearth.passage_blocks import blocks
from hearth.passage_units import units
from hearth.passages import select


def _flight(number: str, arrival: str) -> str:
    return (
        f"# {number}\n\nJFK New York, NY\n\nLHR London, United Kingdom\n\n"
        f"Wednesday 25-Nov-2026 07:52PM EST\n\n{arrival}\n\n"
        + "Base Layer\n\nClassic\n\nOverlays\n\nSunlit Earth\n\n"
        + "## Upcoming flights\n\nDate\n\nDeparture\n\nArrival\n\nAircraft\n\nDuration\n\n"
        + "*Friday 27-Nov-2026*\n\n*08:00PM EST* John F Kennedy Intl - JFK\n\n"
        + "*07:47AM GMT (+1)* Heathrow - LHR\n\nB764\n\n*6h 47m*\n\n"
        + "Past flight notes for planning and history. " * 40
    )


def _doc(url: str, markdown: str) -> Document:
    return Document(
        url=url,
        final_url=url,
        status="ok",
        content_type="html",
        tier="browser",
        markdown=markdown,
        stats=stats(markdown),
        fetched_at=datetime(2026, 11, 26, tzinfo=UTC),
    )


def test_column_labels_written_as_lines_are_not_label_value_pairs() -> None:
    # flightaware.com, 2026-11-26: "Date / Departure / Arrival / Aircraft" were read as
    # two fields with their values, and the reply showed those four words and no time.
    query = "[private text removed]"
    text = select(_flight("DAL1", "Thursday 26-Nov-2026 07:24AM GMT"), query, 8000).text
    assert "07:24AM GMT" in text and "08:00PM EST" in text


def test_a_second_page_is_not_emptied_by_short_lines_the_first_one_shared() -> None:
    # flightaware.com UAL1 after DAL1 showed "0 of 655 words"; airnow.gov Salt Lake City
    # after Fresno lost "Pollutant: PM2.5", the same line on both pages.
    query = "[private text removed]"
    reply = render_batch(
        [
            _doc("https://example.com/DAL1", _flight("DAL1", "Thursday 07:24AM GMT")),
            _doc("https://example.com/UAL1", _flight("UAL1", "Friday 06:10PM SGT")),
        ],
        8000,
        query,
    )
    second = reply.split("## 2\n", 1)[1]
    assert "06:10PM SGT" in second and "LHR London, United Kingdom" in second
    assert "showing 0 of" not in reply


def test_a_list_item_and_its_indented_lines_compete_as_one_passage() -> None:
    # vaneck.com, 2026-11-26: "- Total Net Assets" was shown and its value and "as of"
    # line, indented below it, were skipped; agentconfs.com kept each event's date line
    # and dropped the event's name above it.
    facts = (
        "- NAV\n\n  $422.66\n\n  as of November 25, 2026\n- Total Net Assets\n\n  $56.27B\n\n"
        "  as of November 25, 2026\n- Total Expense Ratio\n\n  0.35%\n- Inception Date\n\n"
        "  12/20/2011"
    )
    page = blocks(f"# SMH Semiconductor ETF\n\n{facts}\n\nThe fund tracks an index.", 8000)
    found = [
        tuple(page[i].text.strip() for i in u.indices)
        for u in units(page, [frozenset()] * len(page), 8000)
    ]
    assert ("- Total Net Assets", "$56.27B", "as of November 25, 2026") in found
    assert ("- Total Expense Ratio", "0.35%") in found
    event = (
        "- JAN **4**\n\n  [WACV 2027](https://example.com/w)\n\n"
        "  Jan 4, 2027 · Orlando, United States"
    )
    page = blocks(
        f"# Conferences\n\n{event}\n- JAN **5**\n\n  [AI Conf](https://example.com/a)", 8000
    )
    found = [
        tuple(page[i].text.strip() for i in u.indices)
        for u in units(page, [frozenset()] * len(page), 8000)
    ]
    assert found[0] == (
        "- JAN **4**",
        "[WACV 2027](https://example.com/w)",
        "Jan 4, 2027 · Orlando, United States",
    )


def test_a_table_after_skipped_words_carries_its_heading_again() -> None:
    # exploratorium.edu/visit: two "| Day | Hours |" tables in one section, the second
    # shown after "[… 41 words skipped …]" with nothing saying whose hours they were.
    table = "| Day | Hours |\n| --- | --- |\n| Friday | {} |\n| Saturday | {} |"
    filler = "\n\n".join(f"Paragraph {n} about the exhibits and the cafe menu." for n in range(30))
    page = (
        f"# Visit\n\n## Store Hours\n\n{table.format('10-5', '10-6')}\n\n{filler}\n\n"
        f"{table.format('11-3', '11-4')}\n\n## Getting here\n\n{filler}"
    )
    text = select(page, "Friday hours", 900).text
    assert text.count("## Store Hours") == 2 and "11-3" in text
