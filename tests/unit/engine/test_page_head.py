"""What a page says before its main text, beside its headings and in its asides."""

from dataclasses import replace

import pytest

from hearth.engine.extract.distiller import distill
from hearth.engine.extract.markdown import to_markdown
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect

WORDS = "Copper lanterns hang above the quiet harbour while the tide turns once more. "


def _node(tag: str, *children: Node | str, box: Rect | None = None, **attrs: str) -> Node:
    rect = box or Rect(300, 400, 700, 200)
    kids = tuple(Node("#text", text=c, rect=rect) if isinstance(c, str) else c for c in children)
    return Node(tag, attrs=attrs, rect=rect, children=kids)


def _read(*body: Node, url: str = "", height: int = 9000) -> str:
    snapshot = PageSnapshot(
        url="https://docs.example/",
        final_url=url or "https://docs.example/ref/Walnut.Ferry.html",
        root=_node("body", *body, box=Rect(0, 0, 1280, height)),
        viewport=(1280, 900),
        scroll_size=(1280, height),
        title="Walnut.Ferry - Basalt manual",
        http_status=200,
        headers={},
    )
    return to_markdown(distill(snapshot, "main").tree)


def _members(*start: Node) -> tuple[Node, ...]:
    return (*start, *(_node("p", WORDS * 3 + str(n)) for n in range(12)))


def _links(count: int, name: str) -> tuple[Node, ...]:
    return tuple(_node("a", f"{name} {n}", href=f"/{name}/{n}") for n in range(count))


def _header(name: Node) -> Node:
    return _node("header", name, _node("pre", "take Ferry of walnut"), _node("p", "Moves crates."))


def test_the_head_before_the_only_article_is_read() -> None:
    text = _read(
        _node("section", _header(_node("h2", "Walnut.Ferry")), _node("article", *_members()))
    )
    assert text.index("Walnut.Ferry") < text.index("take Ferry") < text.index("Moves crates.")
    assert text.index("Moves crates.") < text.index("Copper lanterns")


def test_the_head_before_the_densest_block_is_read_with_the_facts_before_it() -> None:
    facts = _node("table", _node("tr", _node("th", "Licence"), _node("td", "Pebble")))
    head = _node("div", _links(1, "contents")[0], facts, _node("p", "Walnut.Ferry"))
    text = _read(
        _node("div", head, _node("div", _node("p", "Moves crates.")), _node("div", *_members()))
    )
    assert "Pebble" in text
    assert "Moves crates." in text
    assert "contents 0" not in text


def test_an_article_that_names_itself_or_has_its_own_title_gains_nothing() -> None:
    for title in ("Walnut.Ferry", "Rope and tide"):
        article = _node("article", *_members(_node("h1", title)))
        before = _node("div", _node("span", "Walnut.Ferry"))
        text = _read(_node("div", before, _node("p", "Autumn sale!"), article))
        assert text.count("Walnut.Ferry") == (title == "Walnut.Ferry")
        assert "Autumn sale!" not in text


def test_links_forms_and_other_headings_around_the_head_stay_out() -> None:
    advert = _node("div", _node("a", "Hire a drawer today", href="/ad"))
    head = _node("div", _node("h1", "Walnut.Ferry"), _node("div", *_links(5, "shelf")), advert)
    after = (
        _node("div", "Moves crates."),
        _node("div", _node("p", "Autumn sale!"), _links(1, "offer")[0]),
        _node("div", _node("p", "Morning letter"), _node("form", _node("input"))),
        _node("div", _node("h3", "Another tale"), _node("p", "A short teaser.")),
        _node("div", "Teaser without a heading."),
    )
    text = _read(_node("div", _node("p", "Winter news"), head, *after, _node("div", *_members())))
    assert "Walnut.Ferry" in text and "Moves crates." in text
    for word in ("shelf", "drawer", "Autumn", "offer", "Morning", "tale", "easer", "Winter"):
        assert word not in text


def test_a_block_that_holds_the_name_and_furniture_gives_only_the_description() -> None:
    code = _node("div", "Built with ", _links(1, "Rope")[0], _node("code", "rope(3)"))
    story = _node("h2", _node("a", "Another tale", href="/tale"))
    wrapper = _node(
        "div",
        _node("div", "Walnut.Ferry"),
        _node("p", "Moves crates."),
        code,
        _node("div", _node("p", "Autumn sale!"), _links(1, "offer")[0]),
        story,
        _node("p", "A short teaser."),
    )
    text = _read(wrapper, _node("div", *_members()))
    assert "Moves crates." in text and "rope(3)" in text
    assert not any(word in text for word in ("Autumn", "tale", "teaser"))


SITE = "https://docs.example"


@pytest.mark.parametrize(
    ("url", "head"),
    [
        (f"{SITE}/a/123", _node("h1", _node("a", "Harbour Times", href="/"))),
        (f"{SITE}/", _node("header", _node("h1", "Harbour Times"))),
        (f"{SITE}/", _node("h1", "Harbour.Times")),
        (f"{SITE}/harbour-wall", _node("h1", _node("a", _node("span", "Harbour.Wall"), href="/"))),
        (f"{SITE}/harbour-wall-vote", _node("h1", "Harbour wall vote")),
        (f"{SITE}/vote", _node("h2", "The vote count")),
        (f"{SITE}/news", _node("div", _links(1, "News")[0], "News")),
        (f"{SITE}/ref/Walnut.Ferry.html", _node("p", "Walnut.Ferry is a fine way to cross")),
        (f"{SITE}/how-we-moved-to-walnut-js-in-a-week", _node("h1", "Walnut.js")),
        (f"{SITE}/a-b-tour-dates", _node("h1", "A/B")),
        (f"{SITE}/a/123", _node("h1", "settings.json")),
    ],
)
def test_a_logo_a_section_and_a_related_story_are_no_head(url: str, head: Node) -> None:
    promotion = _node("p", "Autumn sale!")
    text = _read(_node("div", head), promotion, _node("div", *_members()), url=url)
    assert text.startswith("Copper lanterns")


def test_the_name_of_a_member_is_not_the_name_of_the_page() -> None:
    head = _node("div", _node("div", "walnut::Ferry Class Reference"))
    member = _node("div", _node("p", "walnut::Ferry::Ferry"), *_members())
    text = _read(_node("div", head, member), url="https://docs.example/classwalnut_1_1Ferry.html")
    assert text.startswith("walnut::Ferry Class Reference")


def test_a_row_of_links_inside_a_heading_is_a_part_of_the_heading() -> None:
    origin = _node("div", "in ", *_links(2, "Crate"), box=Rect(1100, 3000, 130, 12))
    row = _node("h3", origin, _node("code", "lift(rope)"))
    assert "Crate 1" in _read(_node("main", *_members(row)))
    beside = _node("div", origin, _node("code", "lift(rope)"))
    assert "Crate 1" not in _read(_node("main", *_members(beside)))


def test_a_page_that_scrolls_inside_a_box_ends_where_its_text_ends() -> None:
    links = _node("div", *_links(3, "crate"), box=Rect(300, 4000, 700, 30))
    long = _node("div", *_members(links), box=Rect(300, 0, 900, 9000))
    window = _node("div", long, box=Rect(300, 0, 900, 900))
    assert "crate 1" in _read(window, height=900)
    bar = _node("div", *_links(3, "corner"), box=Rect(0, 860, 1280, 40))
    text = _read(window, bar, height=900)
    assert "corner" not in text


def test_an_aside_of_versions_under_the_title_is_read() -> None:
    def page(*aside: Node | str) -> str:
        line = _node("div", *aside, role="complementary", box=Rect(300, 300, 700, 20))
        hero = _node("div", _node("h1", "Walnut.Ferry"), line)
        return _read(_node("main", hero, _node("div", *_members())))

    basalt, pebble = _node("span", "Basalt 8.0+"), _node("span", "Pebble 2.1\N{EN DASH}4.0")
    assert "Basalt 8.0+" in page(basalt, pebble, _node("span", "Beta"))
    for other in (
        _node("p", "Get the morning briefing on Basalt."),
        _node("p", "Basalt at half price today only."),
        _node("p", "Basalt uses cookies to improve your visit."),
        _node("p", "Basalt 19.99"),
        _node("a", "Basalt 8.0+", href="/offer"),
    ):
        assert "Basalt" not in page(other)
    title, text = _node("h1", "Walnut.Ferry"), _node("div", *_members())
    assert "Basalt" not in _read(_node("main", title, text, _node("aside", basalt)))


def _panel(name: str, position: str, *beside: Node) -> str:
    """A page whose whole text stands in one narrow column with a sidebar's class name."""
    rows = tuple(_node("li", f"Harbour stone {n} ", *_links(1, f"stone{n}")) for n in range(40))
    column = _node(
        "div", _node("h2", "Walnut Ferry"), _node("ul", *rows), box=Rect(0, 60, 280, 8000)
    )
    column = replace(column, attrs={"class": name}, styles={"position": position})
    return _read(column, *beside)


def test_a_panel_that_holds_the_whole_page_is_read_whatever_its_name() -> None:
    text = _panel("sidebar", "relative", _node("div", "Map data"))
    assert "Walnut Ferry" in text
    assert "Harbour stone 39" in text


def test_a_sidebar_beside_a_text_is_still_left_out() -> None:
    text = _panel("sidebar", "relative", _node("div", *_members()))
    assert "Copper lanterns" in text
    assert "Harbour stone" not in text


def test_a_floating_panel_is_no_page() -> None:
    assert "Harbour stone" not in _panel("sidebar", "fixed", _node("div", "Map data"))


def _board(screen_columns: int, height: float) -> str:
    """Equal columns side by side, each a list of links under a title that is a button."""

    def column(n: int) -> Node:
        box = Rect(16 + 280 * n, 200, 272, height)
        title = _node("h2", _node("button", f"Quay {n}", box=box), box=box)
        cards = [_node("a", f"Crate {n}-{i}", href=f"/c/{n}/{i}", box=box) for i in range(4)]
        return _node("li", _node("div", title, _node("ol", *cards, box=box), box=box), box=box)

    return _read(
        _node("ol", *(column(n) for n in range(screen_columns)), box=Rect(0, 200, 1280, 600))
    )


def test_every_column_of_a_board_is_read_with_its_title() -> None:
    text = _board(9, 600)
    for n in range(9):
        assert f"Quay {n}" in text
        assert f"Crate {n}-3" in text


def test_a_strip_of_low_cards_keeps_todays_rule_for_its_ends() -> None:
    text = _board(9, 200)
    assert "Crate 2-3" in text
    assert "Crate 8-3" not in text


def test_a_heading_that_only_folds_what_is_below_it_is_a_control() -> None:
    folds = _node("div", _node("h2", _node("button", "Collapse note: Walnut Ferry")))
    text = _read(folds, *_members())
    assert "Collapse note" not in text


def test_a_button_beside_a_heading_text_is_still_a_control() -> None:
    text = _read(_node("div", _node("h2", "Walnut Ferry ", _node("button", "Edit"))), *_members())
    assert "Walnut Ferry" in text
    assert "Edit" not in text
