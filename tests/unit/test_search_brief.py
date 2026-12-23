"""A `search` reply leaves out what repeats and keeps what is new about the question."""

from hearth.answers.evidence.brief import SNIPPET_CHARS, _About, _page, _Shown
from hearth.answers.evidence.listed import render_listed
from hearth.answers.evidence.pack_views import View
from hearth.answers.passages.blocks import blocks
from hearth.models import SearchResponse, SearchResult
from tests.support.fake_engine import page

SITE = "https://garden.example.com"
QUESTION = "What is the copper kettle capacity?"
FACT = "The copper kettle capacity is 9 litres."


def reply(*texts: str, titles: tuple[str, ...] = (), snippets: tuple[str, ...] = ()) -> str:
    """Pages in rank order, then results that were not read."""
    names = titles or ("Workshop notes",) * len(texts)
    read = tuple(SearchResult(title=t, url=f"{SITE}/{i}") for i, t in enumerate(names, 1))
    listed = tuple(
        SearchResult(title="Another place", url=f"{SITE}/s{i}", snippet=s)
        for i, s in enumerate(snippets, 1)
    )
    documents = tuple(page(r.url, text=t) for r, t in zip(read, texts, strict=True))
    response = SearchResponse(query=QUESTION, results=(*read, *listed))
    return render_listed(response, documents, QUESTION, 10_000)


def test_a_fact_another_page_already_showed_is_not_repeated_but_its_result_stays() -> None:
    text = reply(f"{FACT} It was cast in Bern.", FACT, "The copper kettle capacity rose to 12.")
    assert text.count("9 litres") == 1
    assert "rose to 12" in text
    assert f"\n{SITE}/2\n" in text


def test_a_long_paragraph_keeps_the_sentences_that_count() -> None:
    idle = "Paint dries slowly in the damp shed near the lane. " * 4
    text = reply(f"{idle}{FACT} {idle}")
    assert f"… {FACT} …" in text and "damp shed" not in text


def test_words_of_the_pages_own_title_do_not_make_every_part_relevant() -> None:
    parts = (FACT, "The copper kettle stood in Bern until 1931.", "Its capacity fell to 8 in 1950.")
    about_it = reply("\n\n".join(parts), titles=("Copper kettle",))
    assert "9 litres" in about_it and "fell to 8" in about_it and "Bern" not in about_it
    assert "Bern" in reply("\n\n".join(parts), titles=("Workshop notes",))


def test_an_explanation_without_a_name_or_number_stays() -> None:
    why = "A copper kettle loses capacity because lime settles along its inner wall over time."
    assert why in reply(f"{FACT}\n\n{why}")


def test_a_list_item_is_judged_with_the_line_above_the_list() -> None:
    items = "- 9 litres in Bern\n- 12 litres in Oslo"
    text = reply(
        f"The copper kettle capacity by town:\n\n{items}\n\nOther things:\n\n- Paint in Graz"
    )
    assert "capacity by town:" in text and "Bern" in text and "Oslo" in text
    assert "Graz" not in text


def test_the_end_of_a_split_sentence_stays_with_its_beginning() -> None:
    # A paragraph over 1,000 characters is stored in pieces, here cut before the number.
    lead = "The copper kettle capacity in Bern, " + "measured by hand and noted again, " * 28
    pieces = tuple(blocks(f"{lead}was {'nearly ' * 40}9 litres.", 420))
    assert len(pieces) > 1 and "9 litres." in pieces[-1].text
    assert _page(View(pieces), _About(QUESTION, "Notes"), _Shown()) == pieces


def test_passages_stay_as_chosen_when_none_counts() -> None:
    text = "the copper kettle holds about nine litres of water when full"
    assert text in reply(text, titles=("Copper kettle",))


def test_a_snippet_says_only_what_is_new_and_ends_at_its_limit() -> None:
    long = "Oslo lists other pots. " + " ".join(
        f"Boat {n} came over the Skagerrak." for n in range(20, 40)
    )
    text = reply(FACT, snippets=(f"{FACT} A second one stands in Graz.", FACT, long))
    assert "Snippet: A second one stands in Graz." in text
    assert text.count("9 litres") == 1 and f"{SITE}/s2" in text
    shown = text.split(f"{SITE}/s3\nSnippet: ")[1].splitlines()[0]
    assert shown.startswith("Oslo") and len(shown) <= SNIPPET_CHARS + 2
