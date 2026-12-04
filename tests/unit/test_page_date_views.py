"""A date belongs to the article across both extraction modes and every reply budget."""

from datetime import UTC, datetime

import pytest

from hearth.engine.document.assemble import from_snapshot
from hearth.engine.http_first.extract import layout_free_snapshot
from hearth.models import Document, Mode, ScrapeOptions
from hearth.output.document import render_document, render_header
from hearth.raw_resource import RawResource
from hearth.temporal import search_dates

URL = "https://example.org/field-guide"
READ = datetime(2026, 11, 20, tzinfo=UTC)


def page(markdown: str, **meta: str) -> Document:
    return Document(
        url=URL, final_url=URL, status="ok", markdown=markdown, meta=meta, fetched_at=READ
    )


def dates(reply: str) -> list[str]:
    return [
        s
        for s in reply.split("\n\n", 1)[0].splitlines()
        if s.startswith(("Published:", "Updated:"))
    ]


@pytest.mark.parametrize(
    "body",
    [
        "## Changes\n## October 8, 2026\nNew tools.",
        "## Event schedule\n## 2025-12-11\nRegistration.",
        "# Index\n[First](/first)\nUpdated: 2026-01-11\n[Second](/second)\nUpdated: 2026-02-12",
        "## Related articles\n[Other story](/post)\nPublished: 2025-09-16",
        "# Contents\n### [A new chapter](/chapter)\nUpdated: 2025-09-16",
        "We measured samples on 11/18/2026.",
        "Event date: 2026-11-17",
        "Last updated on 10/12/2026",
        "Last updated 2 days ago",
    ],
)
def test_header_ignores_subject_and_card_dates(body: str) -> None:
    doc = page(body)
    assert dates(render_header(doc)) == [d.label for d in search_dates(doc)] == []


@pytest.mark.parametrize("mode", ["main", "full"])
@pytest.mark.parametrize("limit", [None, 1500, 16])
@pytest.mark.parametrize("label", ["Updated: 2026-09-11", "Field notes"])
def test_main_and_full_date_the_same_article(mode: Mode, limit: int | None, label: str) -> None:
    html = (
        "<body><nav><p>Updated: 2025-01-02</p></nav><main><h1>Guide</h1>"
        f"<p>{label}</p><p>{'Take measurements. ' * 160}</p></main></body>"
    )
    snap = layout_free_snapshot(RawResource(URL, URL, 200, {}, html.encode(), READ))
    doc = from_snapshot(snap, ScrapeOptions(mode=mode))
    assert ("2025-01-02" in doc.markdown) == (mode == "full")
    reply = render_document(doc) if limit is None else render_document(doc, limit)
    assert (
        dates(reply)
        == [d.label for d in search_dates(doc)]
        == ([label] if label.startswith("Updated:") else [])
    )


def test_revision_in_a_pipe_separated_byline_keeps_its_visible_calendar_day() -> None:
    doc = page(
        r"September 1, 2025\|Updated November 16, 2026\|5 minutes",
        published_time="2025-09-01T13:00:00Z",
        modified_time="2026-11-17T01:30:00Z",
    )
    assert dates(render_header(doc)) == ["Published: 2025-09-01 · Updated: 2026-11-16"]


def test_author_profile_link_can_precede_corroborated_revision() -> None:
    doc = page(
        "[Field Team](/team) ([@team](/profile))\n\n"
        r"September 1, 2025\|Updated November 16, 2026\|5 minutes",
        author="Field Team",
        published_time="2025-09-01",
        modified_time="2026-11-17T01:30:00Z",
    )
    assert dates(render_header(doc)) == ["Published: 2025-09-01 · Updated: 2026-11-16"]


@pytest.mark.parametrize(
    ("prefix", "published", "modified"),
    [
        ("[Another article](/article)\n", "2025-09-01", "2026-11-17T01:00:00Z"),
        ("## Comments\n", "2025-09-01", "2026-11-17T01:00:00Z"),
        ("```example\n", "2025-09-01", "2026-11-17T01:00:00Z"),
        ("", "2025-10-01", "2026-11-17T01:00:00Z"),
        ("", "2025-09-01", "2026-11-19T01:00:00Z"),
    ],
)
def test_unrelated_pipe_rows_do_not_override_metadata(
    prefix: str, published: str, modified: str
) -> None:
    doc = page(
        prefix + r"September 1, 2025\|Updated November 16, 2026",
        published_time=published,
        modified_time=modified,
    )
    assert "Updated: 2026-11-16" not in render_header(doc)


def test_pipe_row_must_be_complete_and_uncontested() -> None:
    row = r"September 1, 2025\|Updated November 16, 2026"
    meta = {"published_time": "2025-09-01", "modified_time": "2026-11-17T01:00:00Z"}
    for text in (
        "x" * (1800 - len(row) - 1) + "\n" + row + " during an event",
        row + " during an event",
        row + "\n" + row.replace("November 16", "November 17"),
    ):
        assert dates(render_header(page(text, **meta))) == [
            "Published: 2025-09-01 · Updated: 2026-11-17"
        ]


@pytest.mark.parametrize(
    "controls",
    [
        "[Field team](https://example.org/profiles/team)",
        "[Download the data](https://example.net/data)\n\nListen to article 08:12",
    ],
)
def test_label_after_article_controls(controls: str) -> None:
    doc = page(f"# Field guide\n\nIntroduction.\n\n{controls}\n\n*Updated September 11, 2026*")
    doc = doc.model_copy(update={"title": "Field guide | Journal"})
    assert dates(render_header(doc)) == ["Updated: 2026-09-11"]


def test_review_footer_after_citation_of_this_article() -> None:
    cited = "**Suggested citation for this article:** Field team. Field guide. Journal."
    text = f"# Field guide\n\n## [View appendix](/other)\n\n{cited}\n\n"
    text += "Last Reviewed: September 11, 2026"
    doc = page(text).model_copy(update={"title": "Field guide | Journal"})
    assert dates(render_header(doc)) == ["Updated: 2026-09-11"]


@pytest.mark.parametrize(
    "body",
    [
        "## Related articles\n[Field team](https://example.org/profiles/team)",
        "[Other guide](/other)\n[Field team](https://example.org/profiles/team)",
        "[Field team](https://elsewhere.org/profiles/team)",
        "[Featured download](/other)\n\nListen to article 08:12",
        "[Download data](/other)",
        "## [A guide](/other)\n**Suggested citation for this article:** Another title.",
    ],
)
def test_article_controls_cannot_end_a_story_card(body: str) -> None:
    doc = page(f"# Field guide\n\n{body}\n\nLast Updated: September 11, 2026")
    doc = doc.model_copy(update={"title": "Field guide | Journal"})
    assert dates(render_header(doc)) == []


def test_controls_require_the_document_heading() -> None:
    body = "# Another story\n[Contributor](/profile/name)\nUpdated: 2026-09-11"
    doc = page(body).model_copy(update={"title": "Field guide"})
    assert dates(render_header(doc)) == []
