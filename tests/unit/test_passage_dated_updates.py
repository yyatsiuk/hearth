"""A current-state question keeps the status and the newest dated prose entries."""

import pytest

from hearth.passage_blocks import blocks
from hearth.passage_latest_rows import dated_pick
from hearth.passages import select


def test_a_present_question_keeps_the_state_and_the_newest_updates() -> None:
    page = (
        "# Events\n\n## Lock repairs\n\nSeverity\n\nClosed\n\n"
        "**Sep 15 3:27 AM** The east lock has reopened for boats.\n\n"
        "**Sep 15 1:15 AM** The seal is being tested.\n\n"
        "**Apr 03 8:05 PM** The current status of construction is under review.\n\n"
        "**Mar 01 6:05 AM** The current estimate for reopening is very uncertain."
    )
    excerpt = select(page, "current incidents open events status", 170)
    assert "Severity\n\nClosed" in excerpt.text and "reopened for boats" in excerpt.text
    assert "seal is being tested" in excerpt.text and "Apr 03" not in excerpt.text
    assert len(excerpt.text) <= 170


def test_oldest_first_updates_make_room_for_the_latest_and_keep_source_order() -> None:
    page = (
        "# Bridge\n\nBridge status\n\nOne lane open\n\n"
        "2026-08-01 Crews began an inspection of the southern span.\n\n"
        "2026-08-02 All welding is now finished.\n\n"
        "2026-08-03 The northern lane has reopened.\n\n"
        "2026-08-04 The load test passed."
    )
    excerpt = select(page, "What is the latest bridge status?", 155)
    assert "One lane open" in excerpt.text and "2026-08-01" not in excerpt.text
    assert excerpt.text.index("2026-08-03") < excerpt.text.index("2026-08-04")


@pytest.mark.parametrize("asked", ["latest bridge status in April", "bridge status on Apr 03"])
def test_an_explicit_month_or_day_keeps_its_own_update(asked: str) -> None:
    page = (
        "# Bridge\n\n**Sep 15** An inspection is scheduled.\n\n"
        "**April 03** Apr 03: the bridge status was closed during repairs.\n\n"
        "**Mar 01** Crews arrived at the southern span."
    )
    assert "closed during repairs" in select(page, asked, 97).text


def test_an_unrelated_dated_run_does_not_answer_a_present_question() -> None:
    page = (
        "# Library\n\n## Current opening hours\n\nThe desk closes at seven every evening.\n\n"
        "## Work log\n\n03 June 2026 Repairs are finished.\n\n"
        "02 June 2026 A truck is on its way.\n\n01 June 2026 The old rack was removed."
    )
    excerpt = select(page, "What are the current opening hours?", 90)
    assert "desk closes at seven" in excerpt.text and "truck" not in excerpt.text


def test_dated_maintenance_mentions_the_bridge_but_does_not_answer_its_toll() -> None:
    page = (
        "# Bridge\n\nThe current toll is six tokens per crossing.\n\n"
        "## Work log\n\n03 June 2026 Repairs are finished.\n\n"
        "02 June 2026 A truck is on its way.\n\n01 June 2026 The old rack was removed."
    )
    assert "six tokens" in select(page, "What is the current bridge toll?", 95).text


@pytest.mark.parametrize("reverse", [True, False])
def test_yearless_dates_across_new_year_keep_the_january_update(reverse: bool) -> None:
    entries = [
        "Dec 31 Repairs started.",
        "Jan 01 The gate was tested.",
        "Jan 02 The lock reopened.",
    ]
    page = "# Work log\n\n" + "\n\n".join(reversed(entries) if reverse else entries)
    excerpt = select(page, "latest", 44)
    assert "Jan 02 The lock reopened." in excerpt.text and "Dec 31" not in excerpt.text
    assert not excerpt.absent


def test_an_oversized_newest_paragraph_keeps_its_opening_with_the_state() -> None:
    page = (
        "# Updates\n\nWater level\n\nLow\n\n**Apr 04** The lock is closed for repairs. "
        + "Leaking water was found at the lower gate. " * 22
        + "\n\n**Apr 03** The lock was open."
    )
    excerpt = select(page, "current status", 115)
    assert "Water level\n\nLow" in excerpt.text and "The lock is closed" in excerpt.text
    assert "Apr 03" not in excerpt.text and len(excerpt.text) <= 115


@pytest.mark.parametrize(
    ("later", "earlier"),
    [
        ("Oct 1 11:30 AM PDT", "Oct 1 1:00 PM EDT"),
        ("2026-10-01T23:00-05:00", "2026-10-02T02:00Z"),
        ("Jan 02", "Nov 30"),
    ],
)
def test_stamp_order_across_offsets_and_sparse_year_boundaries(later: str, earlier: str) -> None:
    page = f"# Events\n\n**{earlier}** The canal is closed.\n\n**{later}** The canal reopened."
    text = select(page, "current status", 63).text
    assert "The canal reopened." in text and "canal is closed" not in text


def test_the_state_summary_of_one_run_stops_at_the_previous_run() -> None:
    page = (
        "# Repairs\n\nJanuary leak: closed\n\nJan 13 Leak repaired.\n\nJan 12 Leak found.\n\n"
        "September leak: open\n\nSep 15 Crews are patching the pipe.\n\nSep 14 Pipe failed."
    )
    text = select(page, "current status", 100).text
    assert "September leak: open" in text and "Sep 15 Crews are patching" in text
    assert "Jan 13" not in text


@pytest.mark.parametrize("zone", ["XYZ", "+1575"])
def test_incomparable_or_invalid_offsets_defer_to_ordinary_matching(zone: str) -> None:
    page = f"# Repairs\n\nOct 1 11:30 {zone} Pipe restored.\n\nOct 1 12:00 GMT Pipe still leaking."
    assert dated_pick(blocks(page, 100), "current status", 100) is None


def test_a_named_month_stays_explicit_when_a_prose_run_also_looks_like_table_rows() -> None:
    entries = [f"2026-{m:02d}-01 Canal status report number {m}." for m in range(1, 13)]
    page = "# Canal reports\n\n" + "\n\n".join(entries)
    assert dated_pick(blocks(page, 300), "latest canal reports in October", 300) is None


def test_invalid_calendar_day_is_not_a_dated_entry() -> None:
    page = "# Clock\n\n2026-11-00 Invalid day.\n\n2026-11-02 Valid day."
    assert dated_pick(blocks(page, 90), "current status", 90) is None
