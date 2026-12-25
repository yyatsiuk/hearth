"""Story lists and menus around an article: what is dropped, and what must stay."""

import pytest

from hearth.engine.extract.distiller import distill
from hearth.engine.extract.markdown import to_markdown
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect
from hearth.models import ScrapeOptions

URL = "https://news.example.com/world/2026/a-story"
SENTENCE = (
    "The committee met for the third time this week and again postponed its decision "
    "on the harbour bridge, citing a survey that is not yet complete."
)
OG_ARTICLE = {"property": "og:type", "content": "article"}


def n(tag: str, text: str = "", *children: Node, **attrs: str) -> Node:
    parts = ((Node(tag="#text", text=text, rect=Rect(0, 0, 600, 20)),) if text else ()) + children
    return Node(tag=tag, attrs=attrs, rect=Rect(200, 100, 700, 400), children=parts)


def read(
    *nodes: Node,
    meta: dict[str, str] | None = OG_ARTICLE,
    itemtype: str = "",
    title: str = "",
    body_class: str = "",
) -> str:
    head = n("head", "", *([n("meta", "", **meta)] if meta else []))
    attrs = {
        **({"itemtype": itemtype} if itemtype else {}),
        **({"class": body_class} if body_class else {}),
    }
    body = n("body", "", *nodes, **attrs)
    snap = PageSnapshot(url=URL, final_url=URL, root=n("html", "", head, body), title=title)
    return to_markdown(distill(snap).tree, ScrapeOptions())


def article(*extra: Node, **attrs: str) -> Node:
    paragraphs = [n("p", f"{SENTENCE} ({i})") for i in range(3)]
    return n("div", "", n("h1", "Bridge decision postponed again"), *paragraphs, *extra, **attrs)


def card(i: int, host: str = "") -> Node:
    link = n("a", f"Council approves the budget for year {i}", href=f"{host}/news/story-{i}")
    return n("div", "", n("h3", "", link), n("p", "Two hours ago"))


def more_stories() -> list[Node]:
    return [n("h2", "More from Example"), n("section", "", *(card(i) for i in range(4)))]


def test_a_list_of_other_stories_after_an_article_is_dropped_with_its_heading() -> None:
    output = read(article(), *more_stories())
    assert "Bridge decision postponed again" in output and output.count("harbour bridge") == 3
    assert "Council approves" not in output and "More from Example" not in output


def test_headlines_marked_as_top_level_headings_are_still_cards() -> None:
    # Some sites set every headline of a module as <h1> (ctvnews.ca had 33 on one article).
    cards = [
        n("article", "", n("a", "", n("h1", f"Mayor opens bridge number {i}"), href=f"/news/b-{i}"))
        for i in range(4)
    ]
    output = read(
        article(),
        n("h1", "Top Stories"),
        n("section", "", *cards),
        title="Bridge decision postponed again | Example News",
    )
    assert "# Bridge decision postponed again" in output
    assert "Mayor opens bridge" not in output


def test_a_block_that_holds_the_page_title_is_never_dropped() -> None:
    links = [
        n("a", f"Council approves the budget for year {i}", href=f"/news/y-{i}") for i in range(4)
    ]
    header = n("div", "", n("h1", "Bridge decision postponed again"), *links)
    paragraphs = [n("p", f"{SENTENCE} ({i})") for i in range(3)]
    output = read(
        header, n("div", "", *paragraphs), title="Bridge decision postponed again | Example News"
    )
    assert "# Bridge decision postponed again" in output


@pytest.mark.parametrize(
    ("meta", "itemtype"),
    [
        ({"property": "article:published_time", "content": "2026-11-17T08:00:00Z"}, ""),
        (None, "https://schema.org/NewsArticle"),
    ],
)
def test_other_ways_a_page_declares_itself_an_article(
    meta: dict[str, str] | None, itemtype: str
) -> None:
    assert "Council approves" not in read(article(), *more_stories(), meta=meta, itemtype=itemtype)


def test_the_same_list_stays_on_a_page_that_is_not_an_article() -> None:
    # A documentation index or a listing page: there the list is the content.
    output = read(article(), *more_stories(), meta={"property": "og:type", "content": "website"})
    assert output.count("Council approves") == 4 and "More from Example" in output


def test_a_page_of_lists_with_no_article_beside_them_is_left_alone() -> None:
    output = read(n("h1", "World news"), *more_stories())
    assert output.count("Council approves") == 4


def test_a_digest_keeps_its_own_list() -> None:
    # "10 things today": each item links one sentence and goes on. That is the article.
    items = [
        n(
            "li",
            "",
            n("a", f"The council approved budget {i}.", href=f"/news/story-{i}"),
            n("span", " The vote was close, and two members abstained after a long debate."),
        )
        for i in range(5)
    ]
    output = read(n("div", "", n("h1", "Five things today"), n("ol", "", *items)), article())
    assert output.count("The council approved budget") == 5


def test_a_list_inside_the_named_article_body_is_kept() -> None:
    links = [n("li", "", n("a", f"Part {i} of this series", href=f"/series/{i}")) for i in range(4)]
    output = read(
        n("div", "", n("p", "Short intro."), n("ul", "", *links), **{"class": "post-content"}),
        article(),
    )
    assert output.count("of this series") == 4


def test_a_list_written_between_the_paragraphs_is_kept() -> None:
    links = [n("li", "", n("a", f"Earlier report number {i}", href=f"/news/{i}")) for i in range(4)]
    assert read(article(n("ul", "", *links))).count("Earlier report number") == 4


def test_reader_comments_are_not_a_list_of_stories() -> None:
    # A commenter's name is a linked heading, as a headline is (article-aws-builders-jitter).
    comments = [
        n(
            "div",
            "",
            n("h3", "", n("a", f"Ada L{i}", href=f"/users/ada{i}")),
            n("p", "Well explained."),
        )
        for i in range(4)
    ]
    output = read(article(), n("h2", "Responses"), n("section", "", *comments))
    assert output.count("Well explained.") == 4 and "Responses" in output


def post(i: int) -> Node:
    return n("article", "", n("p", f"Text of post {i}. {SENTENCE}"), id=f"post-{i}")


def test_suggestions_stop_at_the_post_with_the_page_title() -> None:
    title = "The engineer's field report"
    story = n(
        "article", "", n("h1", title), n("p", "The field trial ended on Friday."), id="post-9"
    )
    heading = n("h3", "Other posts", **{"class": "related-posts-title"})
    output = read(article(), heading, post(5), post(7), story, title=title)
    assert title in output and "The field trial ended on Friday." in output
    assert "Text of post" not in output


def test_labeled_suggested_posts_are_removed_even_when_reprinted_in_full() -> None:
    # Mensagens renders the suggested posts as full, unlinked articles below this heading.
    suggestions = n("h3", "Você pode gostar...", **{"class": "relatedpoststitle"})
    comments = n("article", "", n("p", "A reader's response."), id="comment-72")
    output = read(
        article(),
        n(
            "article",
            "",
            n("h2", "Editor's appendix"),
            suggestions,
            post(5),
            post(7),
            comments,
            n("p", "The author's closing note."),
        ),
    )
    assert "Você pode gostar" not in output and "Text of post" not in output
    assert "Editor's appendix" in output and "A reader's response." in output
    assert "The author's closing note." in output and output.count("harbour bridge") == 3


def test_nested_articles_without_explicit_suggestion_markup_stay() -> None:
    chapters = n("article", "", n("h3", "Collected dispatches"), post(5), post(7))
    output = read(article(), chapters)
    assert "Collected dispatches" in output and output.count("Text of post") == 2


def test_nested_comment_articles_after_a_related_posts_heading_stay() -> None:
    heading = n("h3", "Related posts", **{"class": "related-posts-title"})
    replies = [
        n("article", "", n("p", f"Reader response {i}."), id=f"comment-{i}") for i in range(3)
    ]
    output = read(article(), n("section", "", heading, *replies))
    assert "Related posts" in output and output.count("Reader response") == 3


@pytest.mark.parametrize(
    "attrs", [{"itemtype": "https://schema.org/Comment"}, {"role": "feed"}, {"role": "comment"}]
)
def test_a_discussion_using_post_ids_for_its_replies_stays(attrs: dict[str, str]) -> None:
    heading = n("h3", "Related posts", **{"class": "related-posts-title"})
    replies = n("section", "", heading, post(5), post(7), **attrs)
    output = read(article(), replies)
    assert "Related posts" in output and output.count("Text of post") == 2


def menu(count: int, host: str = "") -> Node:
    links = [n("a", f"Section number {i}", href=f"{host}/section/{i}") for i in range(count)]
    return n("div", "", *links)


def test_an_unmarked_site_menu_is_dropped() -> None:
    assert "Section number" not in read(menu(9), article())


def test_a_row_of_topic_tags_is_kept() -> None:
    # Too short to be a site menu, and a tag is no headline (article-devto-eventloop
    # requires its tag links).
    tags = [n("a", f"#topic{i}", href=f"/t/topic{i}") for i in range(4)]
    assert read(article(n("div", "", *tags))).count("#topic") == 4


def test_further_reading_that_points_away_from_the_site_is_kept() -> None:
    # A menu points into the site (article-fowler-microservices).
    assert read(article(), menu(9, "https://elsewhere.example.org")).count("Section number") == 9


def test_document_attachments_in_an_article_are_kept_beside_a_separate_story_list() -> None:
    attachments = [
        n("article", "", n("a", f"Download permit form {i}", href=f"/files/{i}", **attrs))
        for i, attrs in enumerate([{"type": "application/pdf"}] * 3 + [{"download": ""}])
    ]
    downloads = n("section", "", n("h2", "Permit attachments"), *attachments)
    output = read(article(downloads), *more_stories())
    assert "## Permit attachments" in output and output.count("[Download permit form") == 4
    assert "Council approves" not in output


def test_an_archive_page_that_calls_itself_an_article_keeps_its_list() -> None:
    # A category page can declare og:type article; its cards are the page, whatever its intro.
    intro = n(
        "div", "", n("h1", "Air fryer recipes"), *(n("p", f"{SENTENCE} ({i})") for i in range(3))
    )
    output = read(
        intro, n("section", "", *(card(i) for i in range(6))), body_class="archive category"
    )
    assert output.count("Council approves") == 6
    # The same page as a single story loses its list.
    story = read(intro, n("section", "", *(card(i) for i in range(6))), body_class="single")
    assert "Council approves" not in story


def test_lists_many_times_longer_than_the_text_beside_them_are_the_page() -> None:
    # An awards roll with one paragraph of introduction: 60 linked entries with a teaser each.
    entries = [
        n(
            "div",
            "",
            n("h3", "", n("a", f"Winner {i} of the harbour prize", href=f"/winners/{i}")),
            n("p", f"The jury praised entry {i} for its use of timber and glass in the old yard."),
        )
        for i in range(60)
    ]
    intro = n("div", "", n("h1", "Prize winners"), *(n("p", f"{SENTENCE} ({i})") for i in range(3)))
    assert read(intro, n("section", "", *entries)).count("Winner") == 60


def test_a_staff_or_service_list_on_a_page_that_calls_itself_an_article_stays() -> None:
    # Many sites declare og:type article on every page; names are short, headlines are not.
    for names in (
        ("Dr Ann Reed", "Dr Bo Lind Hansen", "Prof Cy Dale", "Mr Eli Stone Ward"),
        ("Pump repair at home", "Yearly pond cleaning", "Pump hire by week"),
    ):
        cards = [
            n("div", "", n("h3", "", n("a", name, href=f"/about/{i}")), n("p", "In the main hall"))
            for i, name in enumerate(names)
        ]
        output = read(article(), n("section", "", *cards))
        assert all(name in output for name in names)


def test_a_price_list_on_a_page_that_calls_itself_an_article_stays() -> None:
    rows = [
        n(
            "div",
            "",
            n("a", f"Aster garden pump for ponds, size {i}", href=f"/pumps/{i}"),
            n("span", f"$ {i}9.00"),
        )
        for i in range(1, 5)
    ]
    output = read(article(), n("section", "", *rows))
    assert "size 4" in output and "$ 49.00" in output


def staff_table(area: str, *, headed: bool = True) -> Node:
    def row(tag: str, *cells: str | Node) -> Node:
        return n("tr", "", *(n(tag, c) if isinstance(c, str) else n(tag, "", c) for c in cells))

    rows = [
        row(
            "td",
            n("a", f"Workshop of {craft}, {area}", href=f"/{area}/{craft}"),
            f"Ada {craft.title()}",
            f"Ben {craft.title()}",
        )
        for craft in ("weaving and dyeing", "glass and enamel", "clocks and dials")
    ]
    head = [n("thead", "", row("th", "Workshop", "Lead", "Steward"))] if headed else []
    return n("table", "", *head, n("tbody", "", *rows))


def test_tables_with_column_headings_keep_their_linked_rows() -> None:
    # Each row is one internal link with a name or two beside it, as a teaser card is.
    tables = [
        part
        for area in ("north", "south")
        for part in (n("h3", f"Workshops of the {area}"), staff_table(area))
    ]
    output = read(article(), n("div", "", *tables))
    assert output.count("| [Workshop of") == 6 and output.count("| Workshop | Lead |") == 2
    assert "Ada Weaving And Dyeing | Ben Weaving And Dyeing" in output
    assert "### Workshops of the north" in output and "### Workshops of the south" in output


def test_a_story_list_beside_a_table_in_one_block_is_still_dropped() -> None:
    output = read(article(), n("div", "", staff_table("north"), *more_stories()))
    assert output.count("| [Workshop of") == 3
    assert "Council approves" not in output and "More from Example" not in output


def test_a_layout_table_of_headlines_is_still_dropped() -> None:
    cells = [n("tr", "", n("td", "", card(i)), n("td", "Two hours ago")) for i in range(4)]
    assert "Council approves" not in read(article(), n("table", "", n("tbody", "", *cells)))


def links_to_other_pages() -> Node:
    kinds = (
        "Upper basin gate access keys",
        "Lower basin gate access keys",
        "Personal gate access keys",
    )
    return n("ul", "", *(n("li", "", n("a", k, href=f"/keys/{i}")) for i, k in enumerate(kinds)))


KEYS = "This gate opens with each of the following kinds of key:"
RULE = "Whoever holds a key must also carry the permit of the lock keeper."
MORE = "Here are some more stories you might want to read:"


def test_a_list_between_two_sentences_of_the_author_is_no_story_list() -> None:
    block = n("div", "", n("h3", "Keys"), n("p", KEYS), links_to_other_pages(), n("p", RULE))
    output = read(article(), block)
    assert "Upper basin gate access keys" in output and "Personal gate access" in output


def test_four_stories_between_two_sentences_are_a_story_list() -> None:
    stories = n("ul", "", *(n("li", "", card(i)) for i in range(4)))
    output = read(article(), n("div", "", n("p", MORE), stories, n("p", RULE)))
    assert "Council approves" not in output and "Whoever holds" not in output


@pytest.mark.parametrize("label", [MORE, "Read more on this:", "You may also want to read these"])
def test_a_list_that_ends_its_block_is_a_story_list_whatever_announces_it(label: str) -> None:
    output = read(article(), n("div", "", n("p", label), links_to_other_pages()))
    assert "Upper basin gate" not in output
    headlines = n("ul", "", *(n("li", "", card(i)) for i in range(4)))
    assert "Council approves" not in read(article(), n("p", MORE), headlines)


def test_a_sidebar_of_stories_is_not_spared_for_one_list_of_the_authors() -> None:
    stories = n("section", "", *(card(i) for i in range(6)))
    side = n("div", "", stories, n("p", KEYS), links_to_other_pages(), n("p", RULE))
    assert "Council approves" not in read(article(), side)
