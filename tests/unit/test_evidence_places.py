"""A question that asks for a place prefers the passage that names one it does not already name."""

from hearth.answers.evidence.compose import render
from hearth.answers.evidence.query import parse
from hearth.answers.evidence.ranking import offers
from hearth.answers.evidence.sources import sources
from hearth.models import SearchResponse, SearchResult
from tests.support.fake_engine import page

URL = "https://news.example.com/"


def test_a_place_question_ranks_the_passage_naming_a_new_place_first() -> None:
    # Answers eval 2026-11-19 (news): at 1,000-1,200 characters the reply quoted the lead
    # "a van veered off a mountain road in Nepal" and left out "... in Bhimphedi", which
    # repeats the same question words and adds the place asked for.
    question = (
        "In which place in Northland did a van veer off a coast road, "
        "killing ten people and wounding five?"
    )
    deed = "a passenger van veered off a coast road in {}, killing ten people and wounding five."
    lead, named = deed.format("Northland"), deed.format("Kettlewick")
    filler = "Crashes on the coast are mostly due to poorly kept roads and old vehicles. " * 4
    response = SearchResponse(
        query=question, results=(SearchResult(title="Van crash", url=URL + "1"),)
    )
    doc = page(URL + "1", text="\n\n".join((lead, filler, named, filler)))
    items = sources(response, (doc,), 180)
    ranked, _ = offers(items, question, 180)
    best = " ".join(items[0].page[j].text for j in ranked[0].unit.indices)
    assert "Kettlewick" in best
    reply = render(response, (doc,), question, 1000)
    assert "Kettlewick" in reply


def test_only_a_name_the_question_does_not_hold_counts_as_a_place() -> None:
    q = parse("In which town in Northland did the bridge close in November 2026?")
    assert q.place is not None
    assert q.place("The bridge near Kettlewick closed.")
    assert not q.place("The bridge in Northland closed in November.")
    assert not q.place("It closed on Monday at noon.")
    assert parse("Which version of the parser is current?").place is None
