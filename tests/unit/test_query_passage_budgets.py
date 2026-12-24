"""Default and caller-specified passage budgets on ordinary and aggregate reads."""

import pytest

from hearth.answers.passages.prose_sections import broad_context
from hearth.answers.passages.select import selection
from hearth.models import SearchResponse, SearchResult
from hearth.output.batch import render_batch
from hearth.output.document import render_document
from hearth.search.output import render_search
from tests.support.fake_engine import page
from tests.support.passages_only import passages_only

URL = "https://example.org/guide"


def test_fitting_page_keeps_the_short_answer_its_full_context_identifies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    passages_only(monkeypatch)
    text = (
        "## Incident\n\nThe technician polished a copper pin during shipment. "
        "A wet crate made it corrode.\n\nThe samples reached the warehouse."
    )
    for i in range(8):
        text += f"\n\n## Store {i}\n\nThe copper pin is handled during shipment. "
        text += f"On day {i}, freight arrived.\n\n"
        text += f"The local ledger for store {i} records its daily inventory. " * 18
    query = "Who polished the copper pin and why did it corrode during shipment?"
    doc = page(URL, text=text)
    ordinary = render_document(doc, 30_000, query=query)
    default = render_document(doc, query=query)
    assert "A wet crate made it corrode." in default
    assert "daily inventory" not in default and len(default) <= len(ordinary)


def test_weak_overlap_does_not_add_unscored_introductions_or_filler() -> None:
    text = (
        "## Equipment\n\nCopper washers corrode in salt water.\n\nClerks file invoices.\n\n"
        "## Shipping\n\nTwo warehouses share a loading dock.\n\nSalty mist can corrode brass."
    )
    query = "Why do copper washers corrode?"
    whole = selection(text, query, 30_000)
    context = broad_context(whole, query, 800)
    assert context is not None and "Copper washers corrode" in context.excerpt.text
    assert "Clerks file invoices" not in context.excerpt.text
    assert "Two warehouses" not in context.excerpt.text


@pytest.mark.parametrize("caller", ["scrape", "batch", "search"])
def test_missing_query_respects_explicit_budget_in_each_reader(caller: str) -> None:
    def body(place: str) -> str:
        return (
            "\n\n".join(
                f"## {place} building {i}\n\n" + f"A {place} ledger travels with the clerk. " * 16
                for i in range(6)
            )
            + f"\n\nFinal note from {place}."
        )

    docs = [page(f"{URL}/{site}", text=body(site)) for site in ("coastal", "inland")]
    query = "xenolith"
    if caller == "batch":
        reply = render_batch(docs, 6000, query)
        assert "Final note from inland." in reply
    elif caller == "search":
        found = SearchResult(url=docs[0].url, title="Ledgers", document=docs[0])
        reply = render_search(SearchResponse(query=query, results=(found,)), 6000)
    else:
        reply = render_document(docs[0], 6000, query=query)
    assert "Nothing matched" in reply
    assert "Final note from coastal." in reply


def test_a_why_question_with_one_explanation_keeps_the_small_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    passages_only(monkeypatch)
    answer = "Polished copper rings can turn green during storage."
    trials = (
        f"## Trial {i}\n\nThe green deposits on copper may turn darker. "
        f"The recording for tray {i} is complete. " + "Someone examines the sample daily. " * 8
        for i in range(110)
    )
    doc = page(URL, text=f"## Reaction\n\n{answer}\n\n" + "\n\n".join(trials))
    reply = render_document(doc, query="Why does copper turn green?")
    assert answer in reply and len(reply) < 5500


def test_widening_keeps_a_shorter_section_that_exceeds_the_initial_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    passages_only(monkeypatch)
    delivery = "A wet crate made it corrode."
    text = f"## Incident\n\nThe technician polished a copper pin during shipment. {delivery}\n\n"
    text += " ".join(
        f"The packing manifest for lot {j} documents where the warehouse originally filed the slip."
        for j in range(55)
    )
    for k in range(8):
        text += f"\n\n## Store {k}\n\nThe copper pin is handled during shipment. "
        text += f"Freight {k} arrived.\n\n"
        text += f"The local ledger for store {k} records daily inventory. " * 18
    query = "Who polished the copper pin and how did it corrode during shipment in a train station?"
    doc = page(URL, text=text)
    reply = render_document(doc, query=query)
    assert delivery in reply and "daily inventory" not in reply
    assert len(reply) <= len(render_document(doc, 30_000, query=query))


@pytest.mark.parametrize("caller", ["scrape", "batch", "search"])
def test_oversized_miss_uses_the_supplied_room_for_the_opening(
    caller: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    passages_only(monkeypatch)
    text = "\n\n".join(f"The depot registers parcel {i} each morning." for i in range(300))
    doc = page(URL, text=text)
    query = "xenolith"
    if caller == "batch":
        reply = render_batch([doc], 4000, query)
    elif caller == "search":
        found = SearchResult(url=URL, title="Parcel depot", document=doc)
        reply = render_search(SearchResponse(query=query, results=(found,)), 4000)
    else:
        reply = render_document(doc, 4000, query=query)
    assert "Nothing matched" in reply and text[:2500] in reply
    assert text[:4100] not in reply
    assert text[:1600] not in render_document(doc, query=query)
