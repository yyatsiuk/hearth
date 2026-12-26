"""A block whose whole text already appeared on the page is read once."""

from hearth.engine.document.assemble import from_snapshot
from hearth.engine.snapshot.page import Node, PageSnapshot
from hearth.models import ScrapeOptions
from tests.unit.engine.test_story_lists import SENTENCE, n, read

OTHER = (
    "Ferries will run every twenty minutes while the old bridge is closed to traffic "
    "for the structural survey that starts in June."
)


def page(*nodes: Node) -> str:
    return read(n("main", "", *nodes), meta=None)


def test_a_later_copy_of_a_long_block_is_dropped_on_any_page() -> None:
    desktop = n("div", "", n("p", SENTENCE), n("p", OTHER))
    mobile = n("div", "", n("p", SENTENCE), n("p", OTHER), **{"class": "mobile"})
    output = page(n("h2", "Plans"), desktop, n("h2", "Notes"), mobile)
    assert output.count("harbour bridge") == 1 and output.count("twenty minutes") == 1
    assert "## Plans" in output and "## Notes" in output


def test_a_block_too_short_to_be_more_than_a_label_is_kept() -> None:
    labels = [n("p", "Reply to this comment") for _ in range(3)]
    assert page(*labels).count("Reply to this comment") == 3


def test_code_tables_and_headings_may_repeat() -> None:
    line = "result = client.fetch(resource, retries=3, timeout=30, verify=True)"
    cell = n("td", "Maximum number of requests a client may send in one minute")
    table = lambda: n("table", "", n("tr", "", cell))  # noqa: E731
    output = page(
        n("pre", line), n("p", SENTENCE), n("pre", line), table(), table(), n("h2", SENTENCE)
    )
    assert output.count("client.fetch") == 2
    assert output.count("Maximum number of requests") == 2
    assert output.count("harbour bridge") == 2  # the paragraph once, the heading once


def post(*body: Node, **attrs: str) -> Node:
    return n("div", "", *body, **{"class": "post", **attrs})


def quote(*body: Node) -> Node:
    return n("blockquote", "", n("p", "Dana said:"), *body, **{"class": "quote"})


def test_a_quote_that_copies_a_whole_post_loses_its_body_and_keeps_who_said_it() -> None:
    first = post(n("div", SENTENCE, **{"class": "message"}))
    reply = post(quote(n("div", SENTENCE)), n("p", "Agreed, and the ferries help."))
    output = page(first, reply)
    assert output.count("harbour bridge") == 1
    assert "Dana said:" in output and "Agreed, and the ferries help." in output


def test_a_quote_of_one_paragraph_of_a_longer_post_stays() -> None:
    first = post(n("div", "", n("p", SENTENCE), n("p", OTHER), **{"class": "message"}))
    reply = post(quote(n("p", OTHER)), n("p", "That is the part I meant."))
    assert page(first, reply).count("twenty minutes") == 2


def test_the_same_line_in_two_cards_that_differ_is_data_not_a_copy() -> None:
    dates = "Book by December 31 and travel through March 31 to get the offer"
    cards = [
        n("div", "", n("p", name), n("div", dates), **{"class": "offer"})
        for name in ("Harbour hotel", "Mountain lodge")
    ]
    assert page(*cards).count("travel through March 31") == 2


def test_a_card_shown_twice_is_read_once() -> None:
    card = lambda: n(  # noqa: E731
        "div", "", n("p", "Harbour hotel"), n("div", SENTENCE), **{"class": "offer"}
    )
    assert page(card(), card()).count("Harbour hotel") == 1


def test_one_line_under_two_headings_is_data_not_a_copy() -> None:
    line = n("p", "Portion size: one green, one red, one yellow container and a teaspoon of oil")
    output = page(n("h2", "Soup"), line, n("h2", "Stew"), line)
    assert output.count("Portion size") == 2


def test_one_line_twice_under_one_heading_is_read_once() -> None:
    line = n("p", "Portion size: one green, one red, one yellow container and a teaspoon of oil")
    assert page(n("h2", "Soup"), line, n("p", OTHER), line).count("Portion size") == 1


def test_the_same_list_under_two_headings_is_each_ones_own() -> None:
    # Two plans that include the same things: the second one must not look empty.
    def plan(name: str, price: str) -> Node:
        items = ("Free delivery in every region", "Fitting by our own staff", "Help by telephone")
        features = n("div", "", n("ul", "", *(n("li", item) for item in items)))
        return n("section", "", n("h2", name), features, n("p", price))

    output = page(plan("Home", "Ninety a year"), plan("Farm", "Two hundred a year"))
    assert output.count("Fitting by our own staff") == 2


WARM_UP = "Warm up for ten minutes with easy jogging and then five short strides."


def test_the_same_line_in_every_workout_of_a_plan_is_read_each_time() -> None:
    plan = [
        step
        for day in ("Hills", "Tempo", "Long run", "Rest and stretch")
        for step in (n("p", f"{day}: the main part of this day."), n("p", WARM_UP))
    ]
    assert page(*plan).count("Warm up for ten minutes") == 4


def test_a_slide_cloned_for_a_carousel_is_read_once() -> None:
    slides = [n("div", "", n("p", SENTENCE), n("p", OTHER)) for _ in range(3)]
    output = page(n("div", "", *slides))
    assert output.count("harbour bridge") == 1 and output.count("twenty minutes") == 1


def test_a_page_is_judged_by_all_it_showed_and_not_by_what_is_left_after_its_copies() -> None:
    cards = [n("div", "", n("p", SENTENCE), n("p", OTHER)) for _ in range(6)]
    root = n("html", "", n("body", "", n("main", "", n("p", "Something went wrong."), *cards)))
    url = "https://example.com/story"
    document = from_snapshot(
        PageSnapshot(url=url, final_url=url, root=root, title="A story", http_status=200),
        ScrapeOptions(),
    )
    assert document.status == "ok", document.block
    assert document.markdown.count("harbour bridge") == 1


def operation(path: str, **attrs: str) -> Node:
    summary = n("div", "Opens every gate of the basin named in the request")
    return n("div", "", n("b", f"POST {path}"), summary, **attrs)


def test_two_operations_in_bare_wrappers_keep_the_same_summary() -> None:
    paths = ("/gate/by-array", "/gate/by-list")
    rows = [n("span", "", operation(path, **{"class": "operation"})) for path in paths]
    assert page(n("p", SENTENCE), n("div", "", *rows)).count("Opens every gate") == 2


def test_a_wrapped_twin_of_the_same_operation_is_still_a_copy() -> None:
    rows = [n("span", "", operation("/gate", **{"class": "operation"})) for _ in range(2)]
    assert page(n("p", SENTENCE), n("div", "", *rows)).count("Opens every gate") == 1


def test_a_later_copy_that_lost_some_of_its_links_is_dropped() -> None:
    """A comment folded to plain text keeps the author's link and not those of its text."""
    who = lambda: n("a", "Dana", href="/people/dana")  # noqa: E731
    comment = n("div", "", who(), n("p", SENTENCE, n("a", "Robin", href="/people/robin")))
    folded = n("div", "", who(), n("p", f"{SENTENCE}Robin"))
    output = page(comment, folded)
    assert output.count("harbour bridge") == 1 and "/people/robin" in output


def test_a_copy_with_another_link_and_a_line_without_links_stay() -> None:
    teaser = n("p", "", n("a", SENTENCE, href="/news/bridge"))
    assert page(teaser, n("p", SENTENCE)).count("harbour bridge") == 2
    first, second = (n("p", SENTENCE, n("a", "Read", href=f"/{x}")) for x in ("one", "two"))
    assert page(first, second).count("harbour bridge") == 2
