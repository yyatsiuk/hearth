"""Page ownership and search eligibility across rendered date lines."""

from datetime import UTC, datetime

import pytest

from hearth.answers.evidence.sources import _dates
from hearth.models import Document, SearchResult
from hearth.output.document import render_header
from hearth.temporal import document_dates, search_dates
from hearth.tools.caller import notice_budget

URL = "https://example.org/guide"


def page(body: str, title: str = "Guide", **meta: str) -> Document:
    return Document(
        url=URL,
        final_url=URL,
        status="ok",
        title=title,
        markdown=body,
        meta=meta,
        fetched_at=datetime(2026, 12, 1, tzinfo=UTC),
    )


def labels(doc: Document) -> list[str]:
    return [
        line
        for line in render_header(doc).splitlines()
        if line.startswith(("Published:", "Updated:"))
    ]


@pytest.mark.parametrize(
    ("title", "link", "line"),
    [
        ("Contributors", "[Jane](/authors/jane)", "Updated: 2026-01-11"),
        ("Our team", "[Jane](/profiles/jane)", "Last updated: 2026-11-10"),
    ],
)
def test_directory_profile_has_no_page_date(title: str, link: str, line: str) -> None:
    doc = page(f"# {title}\n{link}\n{line}", title)
    assert labels(doc) == [v.label for v in search_dates(doc)] == []


def test_copy_reports_its_publication_without_confirming_a_search_date() -> None:
    doc = page("Published: 31 Oct 2022", read_instead="https://example.net/copy")
    assert labels(doc) == ["Published: 2022-10-31"]
    assert not search_dates(doc)


@pytest.mark.parametrize("name", ["bad JSON", '{"Published":"2026"}'])
def test_invalid_saved_date_projection_reads_the_page(name: str) -> None:
    assert labels(page("Updated: 2026-01-05", main_datelines=name)) == ["Updated: 2026-01-05"]


@pytest.mark.parametrize(
    "body",
    [
        "# Changes\n## 26 November 2026\nRelease notes.",
        "# Index\n[Other](/other)\nUpdated: 2026-01-11",
        "## Related articles\n[Story](/story)\nPublished: 2025-07-15",
    ],
)
def test_evidence_and_notice_budget_use_the_same_owned_dates(body: str) -> None:
    doc = page(body)
    with notice_budget():
        assert labels(doc) == []
    assert _dates(doc, SearchResult(title="Guide", url=URL), None) == ("", "", "")
    assert not document_dates(doc)


def test_book_publication_after_author_credits() -> None:
    body = (
        "## Guide\n- **Authors:**\n- [Writer](/writer)\n**Publisher:**\n- Press\n"
        "ISBN:978-1-23456-789-7\nPublished:17 December 2009\n**Pages:**\n70"
    )
    assert labels(page(body)) == ["Published: 2009-12-17"]
    assert labels(page("## [Another book](/other)\n" + body.partition("\n")[2])) == []
    assert labels(page("# Library\n" + body, "Library")) == []
    assert labels(page(body.replace("ISBN:", "Inventory:"))) == []
    assert labels(page(body.replace("## Guide", "## Guide: 2nd edition"))) == []
    assert labels(page(body.replace("## Guide", "## GuideDecember 2009"))) == [
        "Published: 2009-12-17"
    ]


def test_named_paper_with_author_list_has_a_publication_date() -> None:
    body = (
        "## Guide\n### [A Writer](/writer), [B Writer](/other)\n"
        "Published: 31 Oct 2022, Last Modified: 08 Feb 2026Proceedings"
    )
    assert labels(page(body, "Guide | Journal")) == ["Published: 2022-10-31"]
    assert labels(page(body, "List of papers")) == []


def test_publication_history_belongs_to_this_record() -> None:
    body = (
        "# Guide\n[Collection](/books)\n[Identifier](/identifier)\n"
        f"Published: 04 October 2019 [Publication History]({URL}#history)"
    )
    assert labels(page(body)) == ["Published: 2019-10-04"]
    assert labels(page(body.replace(URL, URL + "/other"))) == []


def test_visible_author_credit_matches_the_publisher_description() -> None:
    body = "# Guide\nA report on tools.\n[Field team](/people/7)\nLast updated: July 9, 2023"
    assert labels(
        page(body, description="A report on tools. Made by Field team using a notebook.")
    ) == ["Updated: 2023-07-09"]
    assert labels(page(body, description="A report on tools. Made by another team.")) == []


def test_article_player_must_be_in_the_opening_byline() -> None:
    action = "[Download data](/data)\nListen to article 08:12\nUpdated: 2026-01-05"
    assert not labels(page("# Guide\nOne.\nTwo.\nThree.\n" + action))


def test_visible_revision_cannot_precede_publication() -> None:
    body = r"November 17, 2026\|Updated November 16, 2026"
    doc = page(body, published_time="2026-11-17", modified_time="2026-11-17T01:00:00Z")
    # The rejected correction must leave the publisher timestamp intact before resolution.
    from hearth.temporal import _DATELINES  # noqa: PLC0415

    assert _DATELINES.byline_revision(doc).meta == doc.meta


def test_documentation_footer_after_links_is_distinct_from_card_date() -> None:
    card = "[Related guide](/other)\nLast updated 2026-10-05 UTC."
    footer = "The content of this page is licensed under an open license."
    doc = page(
        "# Guide\n" + card + "\nWas this helpful?\n" + footer + "\nLast updated 2026-11-05 UTC."
    )
    assert labels(doc) == ["Updated: 2026-11-05"]
    assert labels(page("# Guide\n" + card)) == []
    assert labels(page("# Guide\n" + footer + "\n" + card)) == []


def test_advisory_revision_after_its_own_history_navigation() -> None:
    body = "# Guide\nPublished: 2026-10-05\n[Revision history](#history)\nUpdated: 2026-11-05"
    assert labels(page(body)) == ["Published: 2026-10-05 · Updated: 2026-11-05"]
    assert labels(page(body.replace("(#history)", "(/other#history)"))) == ["Published: 2026-10-05"]


def test_an_advisory_date_pair_corroborates_its_publisher_metadata() -> None:
    fields = "Published: 2026-10-05\nUpdated: 2026-11-05"
    doc = page(
        "# Guide\n[Download notice](/guide.pdf)\n" + fields + "\n## Releases\n2026-11-08",
        published_time="2026-10-05",
        modified_time="2026-11-05",
    )
    assert labels(doc) == ["Published: 2026-10-05 · Updated: 2026-11-05"]
    other = doc.model_copy(
        update={"markdown": doc.markdown.replace("Updated: 2026-11-05", "Updated: 2026-11-04")}
    )
    assert labels(other) == ["Published: 2026-10-05"]
    for link in ("/other.pdf", "https://["):
        foreign = doc.model_copy(update={"markdown": doc.markdown.replace("/guide.pdf", link)})
        assert labels(foreign) == ["Published: 2026-10-05"]


def test_page_feedback_marks_a_documentation_footer() -> None:
    doc = page("# Guide\n[More](/more)\nWas this page helpful?\nLast updated 2026-11-05 UTC.")
    assert labels(doc) == ["Updated: 2026-11-05"]


def test_history_examples_and_fields_outside_the_opening_stay_hidden() -> None:
    field = f"Published: 04 October 2019 [Publication History]({URL}#dates)"
    for body in ("\n".join(["body"] * 16 + [field]), "```\n" + field + "\n```"):
        assert not labels(page("# Guide\n[Collection](/other)\n" + body))


def test_other_story_metadata_cannot_disarm_the_later_date_check() -> None:
    doc = page(
        "# Guide\n## Related stories\n[Other notice](/other.pdf)\nPublished: 2026-10-05\n"
        "Updated: 2026-11-05\n## Releases\nIssued 2026-11-08",
        published_time="2026-10-05",
        modified_time="2026-11-05",
    )
    assert labels(doc) == ["Published: 2026-10-05"]


@pytest.mark.parametrize(
    "section", ["## Related stories", "## [Another paper](/other)", "## Comments"]
)
def test_a_history_link_in_a_story_section_cannot_date_the_page(section: str) -> None:
    body = f"# Guide\n{section}\n[Other collection](/collection)\n"
    body += f"Published: 04 October 2019 [Publication History]({URL}#history)"
    assert not labels(page(body))


def test_evidence_preserves_a_release_posts_corroborated_byline() -> None:
    address = "https://example.org/2026/09/11/release"
    doc = page("# Guide\nSeptember 11, 2026 · Release Team").model_copy(
        update={"url": address, "final_url": address}
    )
    assert labels(doc) == ["Published: 2026-09-11"]
    assert _dates(doc, SearchResult(title="Guide", url=address), None)[1] == "2026-09-11"


@pytest.mark.parametrize(
    "body",
    [
        "## Advisory A\n[Revision history](#a)\nUpdated: 2026-03-01\n"
        "## Advisory B\n[Version history](#b)\nUpdated: 2026-04-01",
        "## Advisory A\nPublished: 2026-03-01 [Publication History](#v1)\n"
        "## Advisory B\nPublished: 2026-04-01 [Publication History](#v2)",
        f"## Advisory A\nPublished: 2026-03-01 [Publication History]({URL}#v1)",
        "## Other record\n[Revision history](#history)\nUpdated: 2026-03-01",
        "[Version history](#v1)\nUpdated: 2026-03-01\n[Revision history](#v2)",
        "[Revision history](#history)\nUpdated: 2026-03-01\n## Entry B\nPublished: 2026-04-01",
        "[Entry A](/a)\nPublished: 2026-03-01 [Publication History](#v1)\n"
        "[Entry B](/b)\nPublished: 2026-04-01",
        "Published: 2026-02-01\n[Publication history](#history)\nPublished: 2026-03-01",
        "## Entry A\nPublished: 2026-03-01 [Publication history](#a)\n"
        "## Entry B\nUpdated: 2026-04-01",
    ],
)
def test_history_on_an_index_cannot_date_the_page(body: str) -> None:
    doc = page("# Advisories\n" + body, "Advisories")
    assert labels(doc) == [d.label for d in search_dates(doc)] == []
    assert _dates(doc, SearchResult(title="Advisories", url=URL), None) == ("", "", "")


_LINKS = "\n".join(f"- [Guide {n}](/part-{n})" for n in range(5))


@pytest.mark.parametrize(
    ("boundary", "line", "expected"),
    [
        ("---\nWas this article helpful?", "Published: November 4, 2026", "Published"),
        ("---", "Updated 2026-11-04", "Updated"),
        ("Was this page helpful?", "Last updated November 4, 2026", "Updated"),
        ("***", "Last modified: 4 November 2026", "Updated"),
        ("Was this helpful?", "Last reviewed 2026-11-04", "Updated"),
    ],
)
def test_undated_link_list_ends_before_page_dateline(
    boundary: str, line: str, expected: str
) -> None:
    doc = page(f"# Guide\n## Learn more\n{_LINKS}\n{boundary}\n{line}")
    assert labels(doc) == [expected + ": 2026-11-04"]


@pytest.mark.parametrize(
    "body",
    [
        _LINKS + "\nLast updated: November 4, 2026",
        "- [Other](/other)\nPublished: 2026-03-01\n" + _LINKS + "\n---\nUpdated: 2026-11-04",
        "- [Other](/other) · March 1, 2026\n" + _LINKS + "\n---\nUpdated: 2026-11-04",
        "## Sidebar\n" + _LINKS + "\n---\nPublished: November 4, 2026",
        _LINKS + "\n---\nSite last updated November 4, 2026",
        _LINKS + "\n---\n> Published: November 4, 2026",
        "- [A](/a) · 2026-01-01\n- [B](/b) · 2026-02-01\n---\nUpdated: 2026-11-04",
        "## Sidebar\n- Further information\n---\nUpdated: 2026-11-04",
        _LINKS + "\n---\nEffective: 2026-11-04",
    ],
    ids=[
        "card-grid",
        "dated-items",
        "inline-item-date",
        "sidebar",
        "site-wide",
        "quotation",
        "dated-grid",
        "plain-sidebar",
        "effective",
    ],
)
def test_card_or_sidebar_footer_does_not_date_the_page(body: str) -> None:
    assert not document_dates(page("# Guide\n" + body))


@pytest.mark.parametrize(
    ("body", "description"),
    [
        ("A report.\nOther text.\n[Team](/team)", "A report. Made by Team."),
        ("A report.\n[Team](/team)", "Another report. A report. Made by Team."),
    ],
    ids=["credit-position", "description-prefix"],
)
def test_description_credit_must_identify_the_opening_byline(body: str, description: str) -> None:
    assert not labels(page("# Guide\n" + body + "\nUpdated: 2026-04-01", description=description))


def test_notice_sizing_keeps_a_stated_date() -> None:
    doc = page("# Guide\nPublished: November 4, 2026")
    with notice_budget():
        assert labels(doc) == ["Published: 2026-11-04"]


def test_only_the_last_list_precedes_the_document_footer() -> None:
    body = "- [Archive](/old) · 2025-03-01\n\nFurther reading:\n" + _LINKS
    assert labels(page(body + "\n---\nPublished: November 4, 2026")) == ["Published: 2026-11-04"]


def test_dated_standalone_links_do_not_establish_a_footer() -> None:
    body = "[Other](/other)\nPublished: 2025-03-01\n[More](/more)\n"
    assert labels(page(body + "Was this article helpful?\nUpdated: 2026-11-04")) == []


def test_footer_date_after_a_new_link_belongs_to_the_link() -> None:
    body = _LINKS + "\nWas this page helpful?\n- [License](/license)\nUpdated: 2026-11-04"
    assert not labels(page(body))


def test_an_incidental_history_reference_does_not_remove_a_page_field() -> None:
    doc = page("## Publication details\nUpdated: 2026-06-20\nSee [version history](#versions).")
    assert labels(doc) == ["Updated: 2026-06-20"]


def test_a_sibling_record_without_a_date_cannot_share_a_history_link() -> None:
    body = "# Guide\n[Revision history](#revisions)\nUpdated: 2026-03-01\n# Second guide\nSummary"
    assert not labels(page(body))


def test_an_undated_related_list_can_end_at_a_page_footer() -> None:
    body = "# Guide\n## Related articles\n" + _LINKS + "\n---\nPublished: 4 November 2026"
    assert labels(page(body)) == ["Published: 2026-11-04"]


def test_feedback_inside_a_linked_story_cannot_date_the_parent() -> None:
    body = "# Guide\n## [Other story](/story)\n" + _LINKS + "\n---\nPublished: 4 November 2026"
    assert not labels(page(body))


def test_two_linked_records_with_different_field_labels_are_still_two_records() -> None:
    body = "# Guide\n[A](/a)\nPublished: 2026-03-01 [Publication history](#v1)\n"
    doc = page(body + "[B](/b)\nUpdated: 2026-04-01")
    assert not labels(doc)


def test_page_dateline_can_precede_closing_prose_but_must_follow_the_last_list() -> None:
    body = "# Guide\n" + _LINKS + "\n---\nPublished: November 4, 2026\n"
    assert labels(page(body + "Copyright 2026.")) == ["Published: 2026-11-04"]
    assert not labels(page(body + "- [Another record](/more)"))


def test_numeric_dates_on_list_items_also_disqualify_a_footer() -> None:
    body = "- [Bulletin](/other) · 03/07/2026\n" + _LINKS + "\n---\nPublished: November 4, 2026"
    assert not labels(page(body))


@pytest.mark.parametrize("address", ["", URL])
def test_a_fragment_naming_a_linked_record_cannot_date_its_index(address: str) -> None:
    body = "# Guide\n[Advisory A](/advisories/entry-a)\n"
    doc = page(body + f"Published: 2026-03-01 [Publication history]({address}#entry-a)")
    assert not labels(doc)
