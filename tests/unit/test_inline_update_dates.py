"""Page-owned update labels that corroborate a possible read-day stamp."""

from datetime import UTC, date, datetime

import pytest

from hearth.models import Document
from hearth.output.document import render_header
from hearth.search.listing_filters import page_window
from hearth.search.snippet_parts import UNDATED
from hearth.temporal import document_dates

DAY = date(2026, 4, 10)


def reading(body: str) -> Document:
    url = "https://publisher.example/dispatch"
    return Document(
        url=url,
        final_url=url,
        status="ok",
        markdown=body,
        title="Dispatch",
        meta={"modified_time": "2026-04-09"},
        fetched_at=datetime(2026, 4, 10, tzinfo=UTC),
    )


@pytest.mark.parametrize("label", ["Last updated:", "Updated:", "Updated on", "Last reviewed on"])
def test_inline_update_in_the_page_summary_backs_the_stamp(label: str) -> None:
    opening = "# Dispatch\n[Follow](/follow)\n\n" + "Article text. " * 180
    body = f"{opening}\n\nReport summary. {label} April 9, 2026."
    doc = reading(body)
    assert "Updated: 2026-04-09" in render_header(doc)
    assert page_window(doc, date(2026, 4, 3), DAY)[0] == "inside"


@pytest.mark.parametrize(
    "region",
    [
        "## Related\n### Another story\n{}",
        "## Sidebar\n{}",
        "## Comments\n{}",
        "## Widget\n{}",
        "## Footer\n{}",
        "## Example\n{}",
        "---\n{}",
        "- April 9, 2026\n  {}",
        "## April 9, 2026\n{}",
        "[Another story](/other)\n{}",
        "```md\n{}\n```",
        "> {}",
        "`{}`",
        "{}\n# Dispatch",
    ],
)
def test_inline_update_in_other_regions_cannot_back_the_stamp(region: str) -> None:
    body = region.format("Report summary. Last updated: April 9, 2026")
    if not body.endswith("# Dispatch"):
        body = "# Dispatch\nArticle text.\n" + body
    doc = reading(body)
    assert "Updated:" not in render_header(doc)
    assert page_window(doc, date(2026, 4, 3), DAY) == (UNDATED, None)


@pytest.mark.parametrize(
    "label", ["Updated: April 8, 2026", "Updated: April 2026", "Published: April 9, 2026"]
)
def test_inline_update_requires_the_same_full_revision_day(label: str) -> None:
    doc = reading("# Dispatch\nSummary. " + label)
    assert not document_dates(doc)


def test_standalone_revision_in_related_section_belongs_to_the_other_page() -> None:
    doc = reading("# Dispatch\n## Related\nLast updated: April 9, 2026")
    assert not document_dates(doc)


@pytest.mark.parametrize(
    "text",
    [
        "The package was updated on April 9, 2026.",
        'The note quotes "Last updated: April 9, 2026".',
        "Weather widget · Last updated: April 9, 2026.",
        "Upstream source last updated: April 9, 2026.",
    ],
)
def test_other_subjects_and_quoted_labels_are_not_page_updates(text: str) -> None:
    assert not document_dates(reading("# Dispatch\n" + text))


def test_capitalized_inline_field_can_follow_a_count_without_punctuation() -> None:
    doc = reading("Seven notices compiled from two feeds Last updated: April 9, 2026.")
    assert "Updated: 2026-04-09" in render_header(doc)


def test_navigation_home_may_state_its_own_revision_in_its_summary() -> None:
    body = "# Dispatch\nSummary. Updated: April 9, 2026\n## [Books](/books)\n## [News](/news)"
    doc = reading(body).model_copy(update={"final_url": "https://publisher.example/"})
    assert "Updated: 2026-04-09" in render_header(doc)
