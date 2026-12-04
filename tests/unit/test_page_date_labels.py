"""A labelled page date must survive both the scrape header and the search-window reader."""

from datetime import UTC, datetime

import pytest

from hearth.models import Document
from hearth.temporal import document_dates, search_dates

DAY = "2025-10-24"


def readings(title: str, body: str) -> list[list[str]]:
    doc = Document(
        url="https://example.org/manual",
        final_url="https://example.org/manual",
        title=title,
        markdown=body,
        fetched_at=datetime(2026, 1, 1, tzinfo=UTC),
        status="ok",
    )
    return [[p.label for p in read(doc)] for read in (document_dates, search_dates)]


@pytest.mark.parametrize(
    ("field", "kind"),
    [
        ("Posted on: Oct 24, 2025", "Published"),
        ("Posted 24 Oct 2025", "Published"),
        ("- Issued: 2025-10-24", "Published"),
        ("- **Last updated:** 2025/10/24", "Updated"),
        ("* _Last modified_ on 2025/10/24", "Updated"),
        ("+ __First published__: 2025-10-24", "Published"),
        ("| **Issued:** | 24 October 2025 by the editor |", "Published"),
        ("| Last modified | 2025/10/24 |", "Updated"),
    ],
)
def test_label_of_the_document(field: str, kind: str) -> None:
    assert readings("Release notes", "# Release notes\n\n" + field) == [[f"{kind}: {DAY}"]] * 2


@pytest.mark.parametrize(
    ("title", "body"),
    [
        ("Report", "The proposal was Reviewed 2025-10-24 by the committee."),
        ("Notice of annual shareholder meeting", "Date: 2025-10-24"),
        ("Foo review: release notes compared", "Release date: 2025-10-24"),
        ("What's new in Foo 3.2", "Release date: 2025-10-24"),
        ("Version list", "Released: 2025-10-24\n## 3.0 (2025-01-05)"),
        ("Release notes", "Released on: 2025-10-24"),
        ("Release notes", "| Fix published | 2025-10-24 |"),
        ("Report", "| Issued | 2025-10-24 | unrelated |"),
        ("Report", "| Issued: 2025-10-24 | unrelated |"),
        ("Report", "| Reviewed | 2025-10-24 |"),
        ("Report", "| Field | Issued: 2025-10-24 |"),
        ("Report", "© Copyright 2025-10-24"),
        ("Meetup", "Date: 2025-10-24"),
        ("Camera specifications", "Date: 2025-10-24"),
        ("Report", "## Event details\nDate: 2025-10-24"),
        ("Report", "Event date: 2025-10-24"),
        ("Release notes", "| Version | Release date |\n|---|---|\n| 1.0 | 2025-10-24 |"),
        ("Release notes", "| Release date | 2025-10-24 | beta |"),
        ("Release notes", "| Release date | 2025-10-24 (scheduled) |"),
        ("Report", "````text\n```\nIssued: 2025-10-24\n````"),
        ("Report", "~~~\nPosted on: 2025-10-24\n~~~"),
        ("Report", "    Posted: 2025-10-24"),
        ("Report", "> Issued: 2025-10-24"),
        ("Report", "From: editor@example.org\nDate: 2025-10-24\nSubject: Notes"),
        ("Guide", "## Comments\n### Re: guide\nPosted on: 2025-10-24"),
        ("Guide", "Replies\nPosted: 2025-10-24"),
        ("Guide", "## Related articles\n[Other guide](/other)\nPosted: 2025-10-24"),
        ("Pocket radio review", "Release date: 2025-10-24"),
        ("Pocket radio review", "| Release date | 2025-10-24 |"),
        ("Release notes", "Latest patch release 3.1 (Released on 2025-10-24)"),
        ("Report", "Posted: 2025/02/30"),
        ("Report", "Posted: 10/11/2025"),
        ("Report", "Posted: Oct 0024, 2025"),
        ("Report", "Posted: 2025-10-24 to 2025-11-24"),
    ],
)
def test_dates_belonging_to_something_else(title: str, body: str) -> None:
    assert readings(title, f"# {title}\n\n{body}") == [[], []]


@pytest.mark.parametrize(
    ("first", "second"),
    [("Issued", "Posted"), ("- Last updated", "Reviewed"), ("Posted", "Published")],
)
def test_different_days_of_one_kind_include_the_middle(first: str, second: str) -> None:
    padding = "The previous edition is documented here.\n" * 60
    body = (
        f"# Release notes\n{first}: {DAY}\n{padding}"
        f"## Previous edition\n{second}: 2024-10-24\n{padding}"
    )
    assert readings("Release notes", body) == [[], []]


def test_duplicate_formats_of_one_day_agree() -> None:
    body = f"# Notice\nIssued: {DAY}\n\n| Posted on | 24 Oct 2025 |"
    assert readings("Notice", body) == [[f"Published: {DAY}"]] * 2


def test_a_middle_date_can_veto_but_cannot_establish_publication() -> None:
    padding = "More information follows.\n" * 85
    assert readings("Report", f"# Report\n{padding}Posted: {DAY}\n{padding}") == [[], []]


def test_closing_date_after_code_and_related_links_belongs_to_the_page() -> None:
    body = (
        "# Manual\n"
        + "The procedure is documented here.\n" * 70
        + "~~~\n- Updated: 2024-10-24\n~~~\n## Related articles\nPosted: 2023-01-02\n"
        + f"## About this page\n- Last modified: {DAY}"
    )
    assert readings("Manual", body) == [[f"Updated: {DAY}"]] * 2


@pytest.mark.parametrize(
    ("title", "body"),
    [
        ("Guide", "## 1 comment\nPosted on: 2025-10-24"),
        ("Guide", "  ## Related articles\n  - Last updated: 2025-10-24"),
        ("Guide", "## Reply from a reader\n- Last updated: 2025-10-24"),
        ("Guide", "## Reply from a reader\nPosted on: 2025-10-24"),
        ("Release notes", "## Supported controller\n| Release date | 2025-10-24 |"),
        ("Release notes", "## Supported controller 2.0\n| Release date | 2025-10-24 |"),
        ("Annual report launch event", "Date: 2025-10-24"),
        ("Report", "~~~\n## Comments\n~~~\n## Example\n~~~\nPosted on: 2025-10-24\n~~~"),
        ("Release notes", "Posted: 2025-10-24\n## Edition 2\nPosted: 2099-01-01"),
    ],
)
def test_neighboring_subjects_do_not_supply_page_fields(title: str, body: str) -> None:
    assert readings(title, f"# {title}\n{body}") == [[], []]


def test_page_title_can_still_state_the_update() -> None:
    assert readings("Updated: 2025-10-24", "Body text.") == [[f"Updated: {DAY}"]] * 2


def test_removing_cards_cannot_bring_a_middle_field_into_the_opening() -> None:
    cards = "## Related articles\n" + "[Another story](/other)\n" * 100
    assert readings("Report", cards + f"## About this page\nPosted: {DAY}\n" + "Body\n" * 700) == [
        [],
        [],
    ]


@pytest.mark.parametrize(
    "body",
    [
        "[Author](/profile/editor)\nLast updated: October 24, 2025",
        "[Download report](/report.pdf)\nListen to article\n*Updated October 24, 2025*",
        "## [Appendix](/supplement)\n[Back to top](#top)\nLast Reviewed: October 24, 2025",
        "Last updated Oct 24, 2025 · event details last checked Oct 24, 2025",
    ],
)
def test_page_dateline_beside_navigation_or_a_separate_field(body: str) -> None:
    assert readings("Report", "# Report\n" + body) == [[f"Updated: {DAY}"]] * 2


@pytest.mark.parametrize("padding", ["Short.\n" * 20, "Paragraph " * 200 + "\n"])
def test_each_edge_limit_applies_independently(padding: str) -> None:
    assert readings("Report", f"{padding}Posted: {DAY}\n{padding}") == [[], []]


def test_one_reader_submission_under_an_author_heading_is_not_the_article() -> None:
    body = f"# Support guide\n## A reader's workaround\nPosted on: {DAY}"
    assert readings("Support guide", body) == [[], []]


def test_linked_previous_edition_can_disprove_a_posting_date() -> None:
    body = f"# Release notes\nPosted: {DAY}\n" + "## [Earlier version](/old)\nIssued: 2024-01-01"
    assert readings("Release notes", body) == [[], []]


@pytest.mark.parametrize(
    "trailing",
    [
        " by Alex Doe",
        ", 14:05",
        " UTC.",
        " at 5:00 PM EST",
        " - minor edits",
        " | 5 min read",
        " (v3)",
        " UTC",
    ],
)
def test_new_fields_read_a_leading_date_with_trailing_text(trailing: str) -> None:
    for template, kind in [
        ("• **Posted on:** October 24, 2025{}", "Published"),
        ("_Issued_ 24 October 2025{}", "Published"),
        ("- Last updated on 2025/10/24{}", "Updated"),
        ("| **First published:** | 2025/10/24{} |", "Published"),
    ]:
        # In a table a literal pipe in a cell is escaped.
        suffix = trailing.replace("|", r"\|") if template.startswith("|") else trailing
        assert readings("Manual", template.format(suffix)) == [[f"{kind}: {DAY}"]] * 2


@pytest.mark.parametrize("date", ["1989-12-31", "2026-02-01"])
def test_added_field_must_be_plausible_at_read_time(date: str) -> None:
    assert readings("Manual", f"Issued: {date} by the publisher") == [[], []]


@pytest.mark.parametrize("later", ["| Last modified | 2025-01-05 |", "- Updated on 2025/01/05"])
@pytest.mark.parametrize("middle", ["", "Intervening paragraph.\n" * 90])
def test_established_update_survives_conflicting_field(later: str, middle: str) -> None:
    assert readings("Manual", f"Last updated: {DAY}\n{middle}{later}") == [[f"Updated: {DAY}"]] * 2


def test_new_publication_does_not_displace_an_established_revision() -> None:
    assert (
        readings("Manual", f"Posted: 2025-11-01\nUpdated: {DAY} UTC") == [[f"Updated: {DAY}"]] * 2
    )


def test_permalink_byline_keeps_its_date_ahead_of_a_new_field() -> None:
    doc = Document(
        url="https://example.org/2025/10/24/manual",
        final_url="https://example.org/2025/10/24/manual",
        title="Manual",
        markdown=f"# Manual\n{DAY} · by Alex Doe\nPosted on: 2025-10-25",
        fetched_at=datetime(2026, 1, 1, tzinfo=UTC),
        status="ok",
    )
    assert [p.label for p in search_dates(doc)] == [f"Published: {DAY}"]


def test_supplement_keeps_the_financial_year_and_the_byline_spelling_main_reads() -> None:
    title = "Financial statements for the year ended December 31, 2023"
    assert (
        readings(title, f"Issued: {DAY}") == [[f"Published: {DAY}", "Year ended: 2023-12-31"]] * 2
    )
    doc = Document(
        title="Manual",
        url="https://example.org/2025/10/24/manual",
        final_url="https://example.org/2025/10/24/manual",
        markdown="# Manual\nOct 0024, 2025 · by Staff",
        fetched_at=datetime(2026, 1, 1, tzinfo=UTC),
        status="ok",
    )
    assert [p.label for p in search_dates(doc)] == [f"Published: {DAY}"]


def test_only_the_date_needs_to_fit_in_the_opening() -> None:
    suffix = " by the committee" * 200 + "\nBody.\n" * 40
    assert readings("Manual", f"- Posted: {DAY}{suffix}") == [[f"Published: {DAY}"]] * 2
    # Clipping the line after its year must not turn an invalid day into a valid year.
    assert readings("Manual", "x" * 1785 + "\n- Posted: 2025-99-99" + suffix) == [[], []]


def test_added_field_rejects_a_range_in_year_first_slashes() -> None:
    assert readings("Manual", "- Issued: 2025/01/01 to 2025/02/02") == [[], []]


def test_line_initial_reviewed_byline_is_an_established_update() -> None:
    assert readings("Report", "Reviewed 2025-10-24 by the committee.") == [[f"Updated: {DAY}"]] * 2
