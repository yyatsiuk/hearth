"""Page dates in Markdown list items and emphasized labels."""

from datetime import UTC, datetime

import pytest

from hearth.models import Document
from hearth.temporal import document_dates, search_dates


def readings(markdown: str, **overrides: object) -> tuple[list[str], list[str]]:
    doc = Document.model_validate(
        {
            "url": "https://example.org/manual",
            "final_url": "https://example.org/manual",
            "title": "Manual",
            "status": "ok",
            "fetched_at": datetime(2026, 12, 1, tzinfo=UTC),
            "markdown": markdown,
            **overrides,
        }
    )
    return [d.label for d in document_dates(doc)], [d.label for d in search_dates(doc)]


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("- Last updated on 2026 November 20 16:00 GMT", "Updated: 2026-11-20"),
        ("First Published: 2026 November 20 16:00 GMT", "Published: 2026-11-20"),
        ("+ **First published:** 2026 November 20", "Published: 2026-11-20"),
        ("_Last modified_: 2026 November", "Updated: 2026-11"),
        ("• Updated: October 24, 2025 at 5:00 PM EST.", "Updated: 2025-10-24"),
        ("- Valid from: 2025", "Effective: 2025"),
        ("Published: 2026 edition", "Published: 2026"),
        ("Updated: 2025-10-24 - minor edits", "Updated: 2025-10-24"),
    ],
)
def test_labelled_date(line: str, expected: str) -> None:
    assert readings(line) == ([expected], [expected])


@pytest.mark.parametrize(
    "body",
    [
        "- Last modified: 2019-03-11 - the time the resource last changed",
        "- Published: 2026-11-30: Weekly digest",
        "- Posted on 2026-11-30: Weekly digest",
        "## Related articles\n- Updated: 2026-11-20",
        "  ## Comments\n- Modified: 2026-11-20",
        "```text\n- Updated: 2026-11-20\n```",
        "    - Published: 2026-11-20",
        "> - Updated: 2026-11-20",
        "| Last modified | 2026-11-20 |",
        "- Updated: 2026/11/20",
        "- Issued: 2026-11-20",
        "- Published: 1970-01-01",
        "- Updated: 2027-01-01",
        "- © 2026-11-20",
        "- Release date: 2026-11-20",
        "- Event date: 2026-11-20",
        "- Date: 2026-11-20",
        "- We reviewed 2026-11-20 by request",
        "- Updated: 2026 February 30",
    ],
)
def test_lookalikes(body: str) -> None:
    assert readings(body) == ([], [])


def test_each_kind_keeps_its_precision_and_an_established_date_wins() -> None:
    body = (
        "First Published: 2026 November 20 16:00 GMT\n"
        "- Updated: 2026 November 21\n- Published: 2025"
    )
    assert readings(body) == (["Published: 2026-11-20", "Updated: 2026-11-21"],) * 2
    assert (
        readings("- Published: 2026-11-20\nUpdated: 2026-01-02") == (["Updated: 2026-01-02"],) * 2
    )


def test_middle_field_can_veto_but_cannot_establish_a_date() -> None:
    pad = "Intervening paragraph.\n" * 100
    assert readings(f"- Updated: 2026-01-02\n{pad}Modified: 2025-01-01\n{pad}") == ([], [])
    assert readings(f"- Updated: 2026-01-02\n{pad}Modified: **2025-01-01**\n{pad}") == ([], [])
    assert readings(f"{pad}- Updated: 2026-01-02\n{pad}") == ([], [])
    assert readings(f"{pad}- Effective: 2026-01-02") == ([], [])
    assert readings(f"{pad}- Updated: 2026-01-02") == (["Updated: 2026-01-02"],) * 2


def test_permalink_and_metadata_take_precedence_over_list_items() -> None:
    body = "# Manual\n2025-10-24 · by Alex Doe\n- Published: 2026-11-20"
    assert readings(body, final_url="https://example.org/2025/10/24/manual")[1] == [
        "Published: 2025-10-24"
    ]
    assert readings(body, meta={"published_time": "2025-01-05"}) == (["Published: 2025-01-05"],) * 2


def test_refinement_preserves_established_dates_and_metadata() -> None:
    assert (
        readings("Published: 2024 Dec 12\nUpdated: 2024-06-01")
        == (["Published: 2024", "Updated: 2024-06-01"],) * 2
    )
    assert (
        readings("Updated: 2024 Dec 12", meta={"modified_time": "2024-01-01"})
        == (["Updated: 2024-01-01"],) * 2
    )
    for line in ("Published: 2026 December 31", "Published: 2026 September 31"):
        assert readings(line) == (["Published: 2026"],) * 2
    assert (
        readings("Published: 2026 Nov 1\nUpdated: 2026 Nov 20")
        == (["Published: 2026-11-01", "Updated: 2026-11-20"],) * 2
    )


@pytest.mark.parametrize("prefix", ["", "- "])
def test_clock_hour_is_not_a_day(prefix: str) -> None:
    assert readings(prefix + "Updated: 2025 November 16:00 GMT") == (["Updated: 2025-11"],) * 2
    assert readings(prefix + "Effective: 2027 November 20") == (["Effective: 2027-11-20"],) * 2


def test_list_fields_respect_the_first_physical_pdf_page() -> None:
    first = "<!-- page 1 -->\n- Updated: 2026 November 20\n"
    later = "<!-- page 2 -->\n- Updated: 2025-01-01"
    assert readings(first + later, content_type="pdf") == (["Updated: 2026-11-20"],) * 2
    assert readings(later, content_type="pdf", meta={"pdf_first_page": "2"}) == ([], [])
