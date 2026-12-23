"""The order a search would return if it ended now, and whose answers it rests on."""

from hearth.models import SearchResult
from hearth.search.fusion import EngineList
from hearth.search.order_so_far import order_so_far
from hearth.search.parsing import RawResult

QUERY = "how do magnets stick to a fridge"
ABOUT = ("https://physics.example/magnets", "Why magnets stick to a fridge door")
WORD = ("https://dictionary.example/do", "DO | meaning of do in English")


def listing(engine: str, *rows: tuple[str, str]) -> EngineList:
    return EngineList(engine, tuple(RawResult(url=url, title=title) for url, title in rows))


def results(*rows: tuple[str, str]) -> list[SearchResult]:
    return [SearchResult(url=url, title=title) for url, title in rows]


def test_a_page_about_the_questions_first_word_is_not_likely() -> None:
    order = order_so_far(QUERY, results(WORD, ABOUT), (listing("yahoo", WORD, ABOUT),))
    assert order.urls == (WORD[0], ABOUT[0])
    assert order.likely(order.urls) == {ABOUT[0]}
    assert order.engines == 1


def test_an_engine_that_answered_off_the_topic_or_with_nothing_settles_nothing() -> None:
    lists = (listing("yahoo", WORD), listing("yandex", ABOUT), listing("naver"))
    assert order_so_far(QUERY, results(ABOUT, WORD), lists).engines == 1


def test_a_query_without_topic_words_rules_nothing_out() -> None:
    order = order_so_far("a b", results(WORD), (listing("yahoo", WORD),))
    assert order.likely(order.urls) == {WORD[0]}
