"""Ordering results: the learned model where it applies, the formula everywhere else."""

from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from hearth.config import SearchSettings
from hearth.models import SearchOptions, SearchResult
from hearth.search.client import SearxngClient
from hearth.search.features import PAGE_FEATURES, PageText, listing_features
from hearth.search.fusion import FusedResult
from hearth.search.ranker import model_applies, packaged_model, rank
from hearth.search.trees import ModelPayload, TreeModel

ENGINES = ("yahoo", "yandex", "naver")
NONE: frozenset[str] = frozenset()


def fused(name: str, ranks: dict[str, int], title: str = "") -> FusedResult:
    result = SearchResult(title=title, url=f"https://example.com/{name}", engines=tuple(ranks))
    return FusedResult(result=result, ranks=tuple(ranks.items()))


def stump(
    feature: int, threshold: float, left: float, right: float, missing_left: bool
) -> dict[str, Any]:
    return {
        "feature": [feature], "threshold": [threshold], "left": [-1], "right": [-2],
        "missing_left": [missing_left], "leaf": [left, right],
    }  # fmt: skip


def model(*trees: dict[str, Any], features: tuple[str, ...]) -> TreeModel:
    payload = {"version": 1, "trained": "2026-11-17", "engines": list(ENGINES),
               "features": list(features), "trees": list(trees)}  # fmt: skip
    return TreeModel(ModelPayload.model_validate(payload))


def names(ordered: tuple[FusedResult, ...]) -> list[str]:
    return [f.result.url.rsplit("/", 1)[1] for f in ordered]


# Prefers a title that covers the query; knows nothing else.
TITLE_MODEL = model(stump(0, 0.5, left=0.0, right=1.0, missing_left=True), features=("lex:title",))
# Unreadable pages far down, readable pages up, unread pages in between.
PAGE_MODEL = model(
    stump(0, 0.5, left=-2.0, right=1.0, missing_left=True),
    stump(0, -1.0, left=1.5, right=0.0, missing_left=True),
    features=("pl:ok",),
)
RESULTS = (
    fused("first", {"yahoo": 1, "yandex": 1}),
    fused("second", {"yahoo": 2}, title="retry budget"),
    fused("third", {"naver": 3}),
)


def test_the_model_reorders_and_equal_scores_keep_the_formulas_order() -> None:
    ordered = rank("retry budget", RESULTS, ENGINES, NONE, model=TITLE_MODEL)

    assert names(ordered) == ["second", "first", "third"]


async def test_explicitly_disabled_training_engine_keeps_the_formula_order() -> None:
    query = "retry budget"
    first = {"url": "https://example.org/guide", "title": "Guide", "content": query}
    exact = {"url": "https://example.org/retries", "title": query}

    def backend(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/config":
            return httpx.Response(200, json={"engines": [{"name": name} for name in ENGINES[:2]]})
        return httpx.Response(200, json={"results": [first, exact]})

    # Both runs ask the same two engines. An intentional opt-out of the third
    # training engine changes the order even though the listings are identical.
    for disabled, expected in [((), [exact, first]), (("naver",), [first, exact])]:
        client = SearxngClient(
            SearchSettings(disabled_engines=disabled),
            transport=httpx.MockTransport(backend),
            model=lambda: TITLE_MODEL,
        )
        try:
            reply = await client.search(query, SearchOptions(engines="yahoo,yandex"))
        finally:
            await client.close()
        assert [r.url for r in reply.results] == [row["url"] for row in expected]


@pytest.mark.parametrize("has_plain_result", [False, True])
async def test_site_union_uses_best_engine_places_when_both_forms_contribute(
    has_plain_result: bool,
) -> None:
    query = "retry budget limit exceeded"
    site = "manual.example"
    popular = {"url": f"https://{site}/common", "title": "Guide", "content": query}
    exact = {"url": f"https://{site}/exact", "title": query}

    def backend(request: httpx.Request) -> httpx.Response:
        form, engine = (request.url.params[key] for key in ("q", "engines"))
        if form == query:
            rows = [popular] if has_plain_result else []
        else:
            assert form == f"site:{site} {query}"
            rows = [popular, exact] if engine == ENGINES[0] else [popular]
        return httpx.Response(200, json={"results": rows})

    client = SearxngClient(transport=httpx.MockTransport(backend), model=lambda: TITLE_MODEL)
    try:
        reply = await client.search(query, SearchOptions(engines=",".join(ENGINES), site=site))
    finally:
        await client.close()
    assert [row.url for row in reply.results] == (
        [popular["url"], exact["url"]] if has_plain_result else [exact["url"], popular["url"]]
    )


def test_the_model_orders_only_searches_of_the_engines_it_was_trained_on() -> None:
    assert model_applies(TITLE_MODEL, ("naver", "yandex", "yahoo"), NONE)
    # An engine taken off the list is ranked as one that failed; two missing is a new mix.
    assert model_applies(TITLE_MODEL, ("yahoo", "yandex"), NONE)
    assert not model_applies(TITLE_MODEL, ("yahoo",), NONE)
    assert not model_applies(TITLE_MODEL, (*ENGINES, "brave"), NONE)
    assert not model_applies(None, ENGINES, NONE)
    # One engine left is evidence the model never trained on.
    assert model_applies(TITLE_MODEL, ENGINES, frozenset({"naver"}))
    assert not model_applies(TITLE_MODEL, ENGINES, frozenset({"naver", "yandex"}))

    other_engines = rank("retry budget", RESULTS, ("yahoo", "brave"), NONE, model=TITLE_MODEL)

    assert names(other_engines) == ["first", "second", "third"]


def test_without_a_model_the_formula_stands_and_unreadable_pages_move_below() -> None:
    pages = {
        "https://example.com/first": PageText(readable=False),
        "https://example.com/second": PageText(readable=True, text="words", words=40),
    }

    assert names(rank("q", RESULTS, ENGINES, NONE)) == ["first", "second", "third"]
    assert names(rank("q", RESULTS, ENGINES, NONE, pages=pages)) == ["second", "third", "first"]


def test_page_evidence_reaches_the_model_and_an_unread_page_is_missing_not_dead() -> None:
    pages = {
        "https://example.com/first": PageText(readable=False),
        "https://example.com/third": PageText(readable=True, text="some words", words=40),
    }

    ordered = rank("query", RESULTS, ENGINES, NONE, pages=pages, model=PAGE_MODEL)

    # third was read and is fine (1.0), second was not read (-0.5), first is unreadable (-2.0).
    assert names(ordered) == ["third", "second", "first"]
    unread = rank("query", RESULTS, ENGINES, NONE, model=PAGE_MODEL)
    assert names(unread) == ["first", "second", "third"]


def test_a_query_with_no_word_keeps_the_formulas_order_and_any_script_has_words() -> None:
    # Prefers whatever the formula put last, whatever the query is.
    reversing = model(stump(0, 0.4, left=1.0, right=0.0, missing_left=True), features=("today_rr",))

    assert names(rank("query", RESULTS, ENGINES, NONE, model=reversing))[0] == "third"
    assert names(rank("?? -- !!", RESULTS, ENGINES, NONE, model=reversing)) == [
        "first",
        "second",
        "third",
    ]
    # Each script must yield tokens for the ranker.
    for query in ("検索 エンジン", "плівка для авто", "μουσακάς συνταγή"):
        assert names(rank(query, RESULTS, ENGINES, NONE, model=reversing))[0] == "third"


def test_a_title_in_the_querys_script_is_matched() -> None:
    results = (
        fused("first", {"yahoo": 1}, title="Weather in Los Angeles"),
        fused("second", {"yandex": 1}, title="Антигравійна плівка для авто"),
    )

    assert names(rank("антигравійна плівка", results, ENGINES, NONE, model=TITLE_MODEL)) == [
        "second",
        "first",
    ]


def test_the_shipped_model_reads_only_features_the_code_computes() -> None:
    shipped = packaged_model()
    assert shipped is not None, "src/hearth/search/ranker.json is missing or does not validate"

    computed = set(listing_features("q", RESULTS[:1], shipped.engines, NONE)[0]) | set(
        PAGE_FEATURES
    )

    assert set(shipped.payload.features) <= computed
    assert len(shipped.payload.trees) > 0


def test_the_shipped_search_still_asks_every_engine_the_model_knows() -> None:
    """A removed or disabled engine would silently switch the model off for every search."""
    shipped = packaged_model()
    assert shipped is not None
    settings = yaml.safe_load(
        (Path(__file__).parents[2] / "searxng" / "settings.yml").read_text("utf-8")
    )
    enabled = {e["name"] for e in settings["engines"] if not e.get("disabled", False)}
    asked = tuple(e for e in shipped.engines if e in enabled)

    # An engine taken off the list counts as failed; the model still orders the search.
    assert model_applies(shipped, asked, NONE)


def test_a_complete_quote_precedes_a_partial_even_when_the_page_model_prefers_it() -> None:
    partial = fused("partial", {"yahoo": 1}, title="Wind power")
    complete = fused("complete", {"naver": 2}, title="Solar power")
    read = {partial.result.url: PageText(readable=True)}
    assert rank(
        '"solar power"', [partial, complete], ENGINES, NONE, pages=read, model=PAGE_MODEL
    ) == (
        complete,
        partial,
    )


def test_a_full_phrase_with_the_unquoted_qualifier_precedes_a_generic_full_match() -> None:
    generic = fused("sale", {"naver": 1}, title="Portable cells for sale")
    guide = fused("guide", {"naver": 2}, title="How to recycle portable cells")
    partial = fused("partial", {"naver": 3}, title="Recycling cells")
    assert rank('"portable cells" recycling', [generic, partial, guide], ("naver",), NONE) == (
        guide,
        generic,
        partial,
    )


def test_among_equal_phrase_matches_prefer_evidence_in_the_title() -> None:
    def listing(name: str, title: str, snippet: str) -> FusedResult:
        row = fused(name, {"naver": 1}, title)
        return FusedResult(row.result.model_copy(update={"snippet": snippet}), row.ranks)

    mention = listing("mention", "Garden catalog", "Portable cells")
    subject = listing("subject", "Portable cells", "A field guide")
    detail = listing("detail", "Portable cells", "A guide to recycling")
    purpose = listing("purpose", "Recycling portable cells", "")
    assert rank(
        '"portable cells" recycling', [mention, subject, detail, purpose], ("naver",), NONE
    ) == (
        purpose,
        detail,
        subject,
        mention,
    )


def test_an_excluded_word_cannot_promote_a_full_phrase_match() -> None:
    guide = fused("guide", {"naver": 1}, title="Portable cells handbook")
    sale = fused("sale", {"naver": 2}, title="Portable cells discount")
    assert rank('"portable cells" -discount', [guide, sale], ("naver",), NONE) == (guide, sale)


def test_a_qualifier_in_a_dead_pages_title_cannot_displace_a_readable_full_match() -> None:
    guide = fused("guide", {"naver": 1}, title="Portable cells")
    dead = fused("dead", {"naver": 2}, title="Portable cells recycling")
    pages = {guide.result.url: PageText(readable=True), dead.result.url: PageText(readable=False)}
    assert rank('"portable cells" recycling', [dead, guide], ("naver",), NONE, pages=pages) == (
        guide,
        dead,
    )
