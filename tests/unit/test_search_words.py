"""Words in every script, and an English query read exactly as the ranker was trained."""

import re

import pytest

from hearth.models import SearchResult
from hearth.search.features import listing_features, tokenizer
from hearth.search.fusion import FusedResult
from hearth.search.words import ascii_tokens, script_words, tokens

ENGINES = ("yahoo", "duckduckgo web", "swisscows", "yandex", "naver")


@pytest.mark.parametrize(
    ("text", "words"),
    [
        ("Антигравійна ПЛІВКА на авто, ціна", ["антигравіина", "плівка", "на", "авто", "ціна"]),
        ("Παραδοσιακός ΜΟΥΣΑΚΑΣ", ["παραδοσιακοσ", "μουσακασ"]),
        ("味噌汁 作り方", ["味噌", "噌汁", "作り", "り方"]),
        ("自行车链条 法", ["自行", "行车", "车链", "链条", "法"]),
        # One character alone is dropped in a script with spaces, as "a" is in English.
        ("김치찌개 맛있게 끓이는 법", ["김치찌개", "맛있게", "끓이는"]),
        ("طريقة عمل الكنافة", ["طريقة", "عمل", "الكنافة"]),
        ("מתכון לשקשוקה", ["מתכון", "לשקשוקה"]),
        ("गाजर का हलवा", ["गाजर", "का", "हलवा"]),
        ("Crème brûlée, Wärmepumpe, łańcuch", ["creme", "brulee", "warmepumpe", "lancuch"]),
        ("Python 3.14の新機能", ["python", "3.14", "の新", "新機", "機能"]),
    ],
)
def test_every_script_gives_words(text: str, words: list[str]) -> None:
    assert tokens(text) == words


@pytest.mark.parametrize(
    "text",
    [
        "PostgreSQL 18 asynchronous I/O",
        "C++ std::vector vs node.js asyncio_run, budget. -flag v2.1",
        "Federal Reserve FOMC statement October 2026 (site:federalreserve.gov)",
    ],
)
def test_ascii_text_gives_what_the_ascii_pattern_gave(text: str) -> None:
    assert tokens(text) == ascii_tokens(text)


def fused(title: str, url: str = "https://example.com/page") -> FusedResult:
    result = SearchResult(title=title, url=url, engines=("yahoo",))
    return FusedResult(result=result, ranks=(("yahoo", 1),))


def test_an_ascii_query_is_ranked_on_the_words_the_model_was_trained_on() -> None:
    query = "postgresql documentation"
    assert tokenizer(query) is ascii_tokens
    assert tokenizer("crème brûlée") is tokens and tokenizer("плівка") is tokens
    # Words of other scripts in a result were invisible to the model in training, so they
    # stay invisible to it for an English query: the features are what they were.
    mixed = listing_features(query, [fused("Документація PostgreSQL документація")], ENGINES, NONE)
    plain = listing_features(query, [fused("PostgreSQL")], ENGINES, NONE)
    assert mixed == plain


NONE: frozenset[str] = frozenset()


def test_script_words_keep_vowel_signs_and_read_unspaced_runs() -> None:
    # [^\W_]+ cut "पासपोर्ट" at its vowel signs; "प" alone then matched half the page.
    assert script_words("पासपोर्ट नवीनीकरण") == ["पासपोर्ट", "नवीनीकरण"]
    assert script_words("港澳通行证 续签") == ["港澳通行证", "续签"]
    assert script_words("港澳通行证", pairs=True) == ["港澳", "澳通", "通行", "行证"]
    text = "node.js C++ asyncio_run, crème"
    assert script_words(text) == re.findall(r"[^\W_]+", text)
