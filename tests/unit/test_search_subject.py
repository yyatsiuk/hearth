from hearth.models import SearchResult
from hearth.search.features import PageText
from hearth.search.fusion import EngineList, FusedResult
from hearth.search.parsing import RawResult
from hearth.search.ranker import rank
from hearth.search.subject import resolve_site


def missing_site(query: str, lists: list[EngineList]) -> str | None:
    found = resolve_site(query, lists)
    return found.host if found.missing else None


def row(url: str, title: str, snippet: str = "") -> FusedResult:
    return FusedResult(SearchResult(url=url, title=title, snippet=snippet), (("alpha", 1),))


def order(query: str, *items: FusedResult) -> list[str]:
    return [r.result.url for r in rank(query, items, ("alpha",), frozenset())]


def test_manual_with_the_named_switch_precedes_the_explainer() -> None:
    guide = row("https://journal.example/posts/send", "How to use --send-later in Parcel")
    unrelated = row("https://docs.parcel.example/api/install", "Install Parcel")
    manual = row(
        "https://docs.parcel.example/manual/send", "Send a parcel", "--send-later sets a delay"
    )
    query = "Parcel --send-later option"
    assert order(query, guide, unrelated, manual) == [
        manual.result.url,
        guide.result.url,
        unrelated.result.url,
    ]
    assert order(query, guide, unrelated) == [guide.result.url, unrelated.result.url]
    unreadable = {manual.result.url: PageText(False)}
    assert rank(query, [guide, manual], ("alpha",), frozenset(), pages=unreadable)[0] == guide


def test_a_common_word_or_unrelated_docs_host_does_not_identify_a_publisher() -> None:
    guide = row("https://birthdays.example/cakes", "How to make a birthday cake")
    name = row("https://cake.example/blog/birthdays", "How to celebrate a birthday")
    manual = row("https://docs.cake.example/guide/install", "Install the Cake service")
    assert order("how to make a birthday cake", guide, name, manual)[0] == guide.result.url


def test_exact_error_reference_needs_more_than_a_code_on_a_docs_host() -> None:
    guide = row("https://notes.example/fix", "Kiln error Q152 when a pipe closes")
    other = row("https://docs.forge.example/errors/Q152.html", "Q152", "The battery is flat")
    right = row(
        "https://docs.kiln.example/errors/Q152.html", "Q152", "The pipe closes while writing"
    )
    assert order("error[Q152]: pipe closes", guide, other, right) == [
        right.result.url,
        guide.result.url,
        other.result.url,
    ]


def test_followup_uses_a_named_host_or_corroborated_reference_and_requires_its_absence() -> None:
    def listing(url: str, quote: str) -> RawResult:
        return RawResult(url=url, title="Notes about Parcel", content=quote)

    guide = listing("https://journal.example/a", "See https://docs.parcel.example/reference")
    copy = listing("https://journal.example/b", "See https://docs.parcel.example/reference")
    second = listing("https://tutorial.example/a", "Manual at https://docs.parcel.example/options")
    official = listing("https://docs.parcel.example/a", "Another command")

    def lists(*pages: RawResult) -> list[EngineList]:
        return [EngineList("alpha", tuple(pages))]

    query = "Parcel --send-later option"
    assert missing_site(query, lists(guide, second)) == "docs.parcel.example"
    assert missing_site(query, lists(guide, copy)) is None
    assert missing_site(query, lists(guide, second, official)) is None
    assert (
        missing_site("https://docs.parcel.example send option", lists(guide))
        == "docs.parcel.example"
    )
    assert missing_site("make a parcel for storage", lists(guide, copy)) is None


def test_named_publishers_reference_that_answers_a_plain_question() -> None:
    guide = row("https://notes.example/article", "Vellum rotate signing tokens")
    unrelated = row("https://docs.vellum.example/faq/signing", "Contact the signing team")
    manual = row("https://docs.vellum.example/reference/rotate-tokens", "Rotate signing tokens")
    assert order("Vellum rotate signing tokens", guide, unrelated, manual) == [
        manual.result.url,
        guide.result.url,
        unrelated.result.url,
    ]


def test_an_adapter_recognized_package_can_name_its_own_docs_address() -> None:
    listing = RawResult(
        url="https://pypi.org/project/parcel/",
        title="parcel",
        content="Documentation: https://manual.studio.example/parcel",
    )
    assert (
        missing_site("parcel signing token configuration", [EngineList("one", (listing,))])
        == "manual.studio.example"
    )
    assert (
        missing_site("different signing token configuration", [EngineList("one", (listing,))])
        is None
    )


def test_preserve_a_matching_first_party_manual_over_other_editions() -> None:
    first = row(
        "https://vellum.example/docs/current/signer", "Vellum signing guide", "Rotate tokens here"
    )
    old = row("https://vellum.example/docs/1.0/sign", "Rotate signing tokens")
    assert order("Vellum rotate signing tokens", first, old)[0] == first.result.url


def test_a_discussion_can_quote_an_unrelated_homepage() -> None:
    listing = RawResult(
        url="https://github.com/other/parcel/issues/173",
        title="Parcel",
        content="Documentation: https://manual.studio.example/desert",
    )
    assert missing_site("parcel signing tokens", [EngineList("one", (listing,))]) is None


def test_an_acronym_alone_or_a_reference_naming_itself_cannot_promote_a_page() -> None:
    guide = row("https://notes.example/window", "SQL window frame peers in a data warehouse")
    album = row("https://data.example/musicians/sql.html", "SQL", "An album released this year")
    assert order("Data warehouse SQL window frame peers", guide, album)[0] == guide.result.url
    fix = row("https://notes.example/fix", "Error Q152 when a pipe closes")
    entry = row("https://docs.studio.example/Q152.html", "Q152 — Studio", "A copper pipe")
    assert order("error Q152: pipe closes", fix, entry)[0] == fix.result.url


def test_a_resolved_package_host_qualifies_its_answering_manual() -> None:
    guide = row("https://notes.example/sign", "Parcel rotate signing tokens")
    manual = row(
        "https://manual.studio.example/reference/signing", "Rotate signing tokens in Parcel"
    )
    assert (
        rank(
            "Parcel rotate signing tokens",
            [guide, manual],
            ("alpha",),
            frozenset(),
            site="manual.studio.example",
        )[0]
        == manual
    )
    assert resolve_site("docs.parcel.example signing tokens", [EngineList("alpha", ())]).missing


def test_a_mirror_with_the_product_name_keeps_its_place_behind_the_same_manual() -> None:
    path = "/docs/objects/branch/join"
    title, quote = "Branch.join | Parcel", "This method joins two branches and returns the result."
    manual = row("https://developer.studio.example" + path, title, "Sep 1, 2026 · " + quote)
    mirror = row("https://parcel.example" + path, title, quote)
    assert order("parcel branch.join", manual, mirror) == [manual.result.url, mirror.result.url]
