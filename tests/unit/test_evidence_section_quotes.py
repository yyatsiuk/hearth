"""A quoted section includes its answer even when only the question repeats the search terms."""

import pytest

from hearth.answers.evidence import sources as evidence_sources
from hearth.answers.evidence.compose import render
from hearth.models import SearchResponse, SearchResult
from tests.support.fake_engine import page

URL = "https://docs.example.com/note"


def quote(question: str, markdown: str, *, named: bool) -> str:
    result = SearchResult(title=markdown.splitlines()[0][2:], url=URL)
    doc = page(URL, text=markdown)
    if named:
        return render(
            SearchResponse(query=question, results=(result,)), [doc], question, 1_100, named=True
        )
    # A read among several search results competes for a share of one reply limit.
    other = SearchResult(url="https://example.org/index", title="Known issues", snippet=question)
    response = SearchResponse(query=question, results=(result, other))
    return render(
        response,
        [doc, page(other.url, text=f"# Known issues\n\nReported issue: {question}.")],
        question,
        1_100,
    )


@pytest.mark.parametrize("named", [False, True], ids=["search", "url"])
@pytest.mark.parametrize("previous", ["3.1", "version 3.1"])
def test_a_release_section_supplies_a_child_entry(named: bool, previous: str) -> None:
    question = f"Loom 3.2 backwards incompatible changes from {previous}"
    mentions = [
        f"### Feature {n}\n\nThe Loom 3.2 planner gains option {n} for upgrading from version 3.1."
        for n in range(18)
    ]
    markdown = "\n\n".join(
        [
            "# Loom 3.2",
            "These Loom 3.2 notes describe backwards incompatible changes from 3.1.",
            *mentions,
            "## Backwards incompatible changes in 3.2",
            "### File headers",
            "The file header now reserves the high bit.",
            "## Other changes",
            "New logging options are available.",
        ]
    )
    text = quote(question, markdown, named=named)

    assert "## Backwards incompatible changes in 3.2" in text
    assert "The file header now reserves the high bit." in text
    assert "### Feature" not in text


@pytest.mark.parametrize("named", [False, True], ids=["search", "url"])
@pytest.mark.parametrize("label", ["Accepted answer", "Top answer", "Answer"])
def test_quote_opens_with_the_answer_to_the_page_question(label: str, named: bool) -> None:
    question = 'Loom "cursor expires after migration" fix'
    markdown = "\n\n".join(
        [
            "# Why does my cursor expire? Cursor expires after migration",
            *(
                f'Trial {n} shows the error "cursor expires after migration" in Loom.'
                for n in range(30)
            ),
            f"## {label}",
            "**Contributor** · score 2 · date unavailable",
            "Reopen the reader on the new generation before advancing it:",
            "```text\nreader = reopen(generation)\n```",
            "### See also",
            "- Can I fix the Loom cursor expires after migration error?",
            "## Answer",
            "I also see this warning.",
        ]
    )
    text = quote(question, markdown, named=named)

    assert "Reopen the reader on the new generation" in text
    assert "reader = reopen(generation)" in text
    assert "Trial 0" not in text


def test_unrelated_accepted_answer_does_not_hide_a_requested_side_topic() -> None:
    markdown = (
        "# Why does my cursor expire?\n\nEntries can fall out of the buffer.\n\n"
        "## Accepted answer\n\nReopen the reader.\n\n"
        + "\n\n".join(f"Note {n}: More details on the reader." for n in range(35))
        + "\n\n## Appendix\n\nThe compaction timer defaults to ten minutes."
    )
    assert "defaults to ten minutes" in quote("compaction timer", markdown, named=False)


@pytest.mark.parametrize("named", [False, True], ids=["search", "url"])
def test_a_question_reprint_in_a_heading_loses_to_its_answer(named: bool) -> None:
    markdown = "\n\n".join(
        [
            "# Why does my cursor expire? Cursor expires after migration",
            "## Cursor expires after migration",
            *(f'Trial {n} reports "cursor expires after migration".' for n in range(30)),
            "## Accepted answer",
            "Reopen the reader on the new generation.",
        ]
    )
    text = quote("cursor expires after migration", markdown, named=named)
    assert "Reopen the reader" in text and "Trial 0" not in text


def test_an_answer_heading_in_a_technical_manual_does_not_make_it_a_question_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    markdown = "\n\n".join(
        [
            "# Loom cursor migrations",
            "## Answer",
            "Press this key to pick up an incoming call.",
            *(f"Dial {n} to hear the routing menu." for n in range(40)),
            "## Operational notes",
            "Loom cursor migration failures are recoverable with the replay command.",
        ]
    )
    text = quote("Loom cursor migration failures", markdown, named=False)
    assert "replay command" in text
    monkeypatch.setattr(evidence_sources, "section_quote", lambda *_, **__: ())
    assert text == quote("Loom cursor migration failures", markdown, named=False)


def test_named_section_can_use_the_unused_share_of_an_unrelated_page() -> None:
    question = "reversible methods"
    rules = [f"Rule {n}: The value must be saved before changing it." for n in range(12)]
    markdown = "\n\n".join(
        [
            "# Handbook",
            "## Reversible methods",
            "Recovery rules",
            *rules,
            "## Tools",
            "Use a wrench.",
        ]
    )
    hits = (
        SearchResult(title="Handbook", url=URL),
        SearchResult(title="Weather", url="https://example.org/weather"),
    )
    response = SearchResponse(query=question, results=hits)
    docs = [page(URL, text=markdown), page(hits[1].url, text="# Weather\n\nCloudy all day.")]
    text = render(response, docs, question, 1_100)
    assert all(rule in text for rule in rules)
    assert text.count("Recovery rules") == 1
    assert len(text) <= 1_100


def test_ranked_evidence_names_the_term_that_owns_a_matching_description() -> None:
    markdown = "\n\n".join(
        [
            "# Tool guide",
            "**Braid**",
            "Three colors are available for the cover.",
            *(f"Unrelated note {n} describes storage and shelf life." for n in range(36)),
            "The sealing compound uses amber wax.",
            "**Ring**",
            "It slides into the lower slot.",
        ]
    )
    text = quote("Does the ring or another part use amber wax?", markdown, named=False)
    assert "The sealing compound uses amber wax." in text
    assert "**Braid**" in text and text.index("**Braid**") < text.index("sealing compound")
