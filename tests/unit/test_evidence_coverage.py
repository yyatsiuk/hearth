"""Facts and follow-up sources retained in the first evidence reply."""

from hearth.answers.evidence.compose import render
from hearth.answers.evidence.query import follow_up
from hearth.models import SearchResponse, SearchResult
from tests.support.fake_engine import page


def test_keeps_the_subject_of_a_matching_sentence_split_in_two() -> None:
    url = "https://example.org/strike"
    response = SearchResponse(results=(SearchResult(url=url, title="Industrial news"),), query="")
    introduction = "The Northern Manufacturers Association and the Regional Trade Council"
    padding = " acting under the terms of their joint resolution"
    paragraph = (
        introduction + padding * 3 + " threatened to close factories indefinitely without pay."
    )
    text = "# Regional updates\n\n" + paragraph + "\n\n" + "Industry bulletin. " * 80
    reply = render(
        response,
        (page(url, text=text),),
        "Who threatened to close factories indefinitely without pay?",
        1200,
    )
    assert paragraph in reply


def test_two_part_question_exposes_shared_related_destination_within_budget() -> None:
    first, second = "https://example.org/sky/mission", "https://example.net/history"
    onward = "https://example.org/sky/comet/measurements"
    unrelated = "https://example.org/contact"
    text = "The Sky mission reached the comet during its maiden voyage."
    response = SearchResponse(
        query="", results=tuple(SearchResult(url=u, title="Sky mission") for u in (first, second))
    )
    docs = tuple(
        page(u, text=text).model_copy(update={"links": (unrelated, onward, first)})
        for u in (first, second)
    )
    question = "Which comet did the Sky mission visit, and what measurements were published?"
    reply = render(response, docs, question, 1200)
    assert onward in reply and unrelated not in reply and len(reply) <= 1200
    assert onward not in render(response, docs, "Which comet did the Sky mission visit?", 1200)


def test_sparse_listings_suggest_a_new_search_only_if_a_fact_is_missing() -> None:
    full = "Which coastal town hosted the annual lantern festival after the bridge reopened?"
    urls = ("https://example.org/ferry", "https://example.net/lantern")
    response = SearchResponse(
        query=full,
        results=tuple(
            SearchResult(url=u, title=t, snippet=s)
            for u, t, s in zip(
                urls,
                ("Coastal ferry timetable", "Lantern loans"),
                ("Bridge approach.", "Daily rentals and fees."),
                strict=True,
            )
        ),
    )
    reply = render(response, (), full, 1000)
    assert "shorter search" in reply and len(reply) <= 1000


def test_compound_question_can_cite_an_unread_listing_and_a_separate_read_fact() -> None:
    q = "Who won the 2015 Lantern Fellowship, and where did the recipient study navigation?"
    award = "https://example.org/lantern/2015/award"
    summary = "https://example.org/lantern/2015/history"
    school = "https://example.net/biographies/recipient"
    response = SearchResponse(
        query=q,
        results=(
            SearchResult(url=summary, title="2015 Lantern Fellowship"),
            SearchResult(url=school, title="Recipient biography"),
            SearchResult(
                url=award,
                title="Award announcement",
                snippet="The council awarded the fellowship to Alora Fen.",
            ),
        ),
    )
    ceremony = "\n\n".join(
        f"The 2015 Lantern Fellowship ceremony welcomed group {i}." for i in range(24)
    )
    docs = (
        page(summary, text=ceremony, links=(award,)),
        page(school, text="The recipient studied navigation at Mariner College.", links=(award,)),
    )
    reply = render(response, docs, q, 1600)
    assert "Snippet: The council awarded the fellowship to Alora Fen." in reply
    assert "studied navigation at Mariner College" in reply and len(reply) <= 1600


def test_last_item_in_a_list_is_one_question() -> None:
    assert not follow_up("The shipment went to Harbor, Cove, and which other port?")
    assert (
        follow_up("Which port received the shipment, and when did it arrive?")
        == "when did it arrive?"
    )


def test_unread_listed_pdf_linked_from_a_read_catalog_is_visible() -> None:
    landing = "https://example.org/catalog/field-report"
    file = "https://example.org/files/field-report.pdf"
    text = "This catalog describes the annual report on native trees. " * 10
    response = SearchResponse(
        query="",
        results=(
            SearchResult(url=landing, title="Library catalog of native trees"),
            SearchResult(url=file, title="Digitized original"),
        ),
    )
    doc = page(landing, text=text, links=(file,))
    question = "Which species did the annual report call the most common native tree?"
    reply = render(response, (doc,), question, 1200)
    assert f"Full document linked by [1] (unread): {file}" in reply and len(reply) <= 1200
    assert "Full document linked" not in render(
        response, (page(landing, text=text),), question, 1200
    )


def test_single_report_with_conflicting_units_gives_the_arithmetic_check() -> None:
    url = "https://example.org/equipment"
    response = SearchResponse(query="", results=(SearchResult(url=url, title="Storage bin"),))
    question = "What is the maximum weight of the storage bin in kilograms?"
    for kg, expected in [(912, True), (907, False)]:
        doc = page(url, text=f"Maximum weight: 2,000 lb ({kg} kg).")
        reply = render(response, (doc,), question, 1000)
        assert ("2,000 lb converts to about 907 kg" in reply) == expected
    adjacent = page(url, text="Maximum weight: 912 kg. Spare load: 2,000 lb (912 kg).")
    assert "Unit check" not in render(response, (adjacent,), question, 1000)


def test_repeated_lookup_pages_leave_room_for_an_unread_subject_source() -> None:
    q = "What was the name of the subdivision where Marina Vale lived in the Riverton series?"
    feed, clues = "https://example.org/topics/condo", "https://example.net/clues/condo"
    source = "https://example.com/riverton/characters"
    echo = (
        "Watch short videos about the subdivision where Marina Vale lived in the Riverton series."
    )
    clue = "Answers for Marina Vale Riverton subdivision. Search for crossword clues in our index."
    response = SearchResponse(
        query=q,
        results=(
            SearchResult(url=feed, title=q, snippet=echo),
            SearchResult(url=clues, title=q, snippet=clue),
            SearchResult(url=source, title="Riverton cast", snippet="Marina Vale plays the lead."),
        ),
    )
    docs = (page(feed, text=f"# {q}\n\n" + echo * 5), page(clues, text=clue * 5))
    reply = render(response, docs, q, 800)
    assert source in reply and "together with evidence" in reply and len(reply) <= 800
    clue_request = f"Find crossword clues for the question: {q}"
    clue_reply = render(response, docs, clue_request, 800)
    assert "together with evidence" not in clue_reply


def test_date_lookup_finds_the_full_date_in_a_spanish_source() -> None:
    urls = ("https://example.org/guide", "https://example.es/municipio")
    response = SearchResponse(
        query="",
        results=tuple(SearchResult(url=url, title="Puerto Claro") for url in urls),
    )
    docs = (
        page(
            urls[0],
            text="# Puerto Claro\n\n"
            + "\n\n".join(f"Puerto Claro municipality has {n} visitors." for n in range(40)),
        ),
        page(
            urls[1],
            text="# Puerto Claro\n\nEl municipio se encuentra en el valle."
            "\n\n- Fundación: 18 de abril de 1821",
        ),
    )
    for question in (
        "Puerto Claro municipality founded date (day month year)",
        "When was Puerto Claro founded?",
    ):
        reply = render(response, docs, question, 1000)
        assert "Fundación: 18 de abril de 1821" in reply
        assert len(reply) <= 1000


def test_supplied_transcript_with_one_oversized_fence_can_supply_evidence() -> None:
    url = "https://example.org/transcript"
    response = SearchResponse(query="", results=(SearchResult(url=url, title="Journal"),))
    text = "The surveyors continued their work during the winter months.\n\n" * 100
    match = "The preferred tree for sheltering was the silver birch."
    doc = page(url, text=f"# Journal\n\n```\n{text}{match}\n```")
    reply = render(response, (doc,), "Which tree was preferred for sheltering?", 1000)
    assert match in reply
    assert len(reply) <= 1000
