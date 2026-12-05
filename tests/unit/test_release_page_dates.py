"""The release named in the address and heading can date its own notes."""

from datetime import UTC, datetime

import pytest

from hearth.models import Document
from hearth.temporal import document_dates


def reading(path: str, title: str, text: str) -> list[str]:
    url = "https://press.example" + path
    doc = Document(
        url=url,
        final_url=url,
        title=title,
        markdown=text,
        status="ok",
        fetched_at=datetime(2026, 7, 12, tzinfo=UTC),
    )
    return [d.label for d in document_dates(doc)]


@pytest.mark.parametrize(
    ("path", "title", "body"),
    [
        (
            "/releases/3.4/",
            "Guide: Release Notes",
            "# Release Notes\n## Widget 3.4\n**Release date:** 2025-02-03",
        ),
        (
            "/download/release/widget-340/",
            "Widget Release Widget 3.4.0",
            "# Widget 3.4.0\nNote: Widget 3.4.0 has been superseded by"
            " [Widget 3.5](/other).\n**Release date:** Feb. 3, 2025",
        ),
        (
            "/blog/release/v3.4.0",
            "Widget — Widget 3.4.0",
            "# Widget 3.4.0\nField team\nWidget 3.4.0\n##"
            " 2025-02-03, Version 3.4.0 (stable), @team",
        ),
    ],
)
def test_one_identified_release(path: str, title: str, body: str) -> None:
    assert reading(path, title, body) == ["Published: 2025-02-03"]


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/releases/", "# Widget 3.4\nRelease date: 2025-02-03"),
        ("/about/3.4/", "# Widget 3.4\nRelease date: 2025-02-03"),
        ("/release/3.4/", "# Widget 3.41\nRelease date: 2025-02-03"),
        ("/release/3.4/", "# Widget 3.4\n## Next release\nRelease date: 2025-02-03"),
        ("/release/3.4/", "# Widget 3.4\n[Another build](/other)\nRelease date: 2025-02-03"),
        ("/release/3.4/", "# Widget 3.4\n```\nRelease date: 2025-02-03\n```"),
        ("/release/3.4/", "# Widget 3.4\n## 2025-02-03, Version 3.5"),
        ("/release/3.4/", "# Widget 3.4\nRelease date: 2028-02-03"),
    ],
)
def test_subject_archive_example_or_different_version(path: str, body: str) -> None:
    assert reading(path, "Widget 3.4", body) == []


def test_a_release_field_after_unrelated_prose_cannot_date_the_page() -> None:
    body = "# Widget 3.4\nDependencies\nOther tool 2.0\nRelease date: 2025-02-03"
    assert reading("/release/3.4", "Widget 3.4", body) == []


def test_a_future_release_does_not_displace_a_valid_page_timestamp() -> None:
    url = "https://press.example/release/3.4"
    doc = Document(
        url=url,
        final_url=url,
        title="Widget 3.4",
        markdown="# Widget 3.4\nRelease date: 2028-02-03",
        status="ok",
        fetched_at=datetime(2026, 7, 12, tzinfo=UTC),
        meta={"published_time": "2025-02-03"},
    )
    assert [v.label for v in document_dates(doc)] == ["Published: 2025-02-03"]


def test_an_incomplete_field_is_not_a_release_date() -> None:
    text = "# Widget 3.4\nRelease date: 2025-02-03"
    assert (
        reading("/release/3.4", "Widget 3.4", "\n" * (1800 - len(text)) + text + " (other build)")
        == []
    )


def test_identical_heading_and_title_still_need_the_permalink_version() -> None:
    assert reading("/release/v3.5", "Widget 3.4", "# Widget 3.4\nRelease date: 2025-02-03") == []
