"""A focused reply never shrinks a page that was read to a few labels or to nothing."""

from datetime import UTC, datetime

from hearth.document_output import render_batch
from hearth.models import Document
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
    assert "06:10PM SGT" in second and "Date\n\nDeparture" in second
    assert "showing 0 of" not in reply
