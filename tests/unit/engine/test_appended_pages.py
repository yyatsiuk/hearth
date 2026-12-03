"""Stories an infinite scroll appends below the one asked for are other pages.

news-techcrunch-k8s, 2026-11-19: each appended story came as a wrapper with its own
headline and `<main>`, and a longer one was taken as the page. The stories are made up.
"""

from hearth.engine.document.assemble import from_snapshot
from hearth.engine.extract.appended_pages import prune_appended_pages
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect
from hearth.models import ScrapeOptions

URL = "https://news.example/2018/06/06/harbour-cranes/"
OWN = "The harbour replaced its cranes in one summer and kept every berth open meanwhile."
NEXT = "A later story about rail freight that the page appended while it was scrolled down."
BOX = Rect(0, 0, 1200, 900)


def _el(tag: str, *children: Node, **attrs: str) -> Node:
    return Node(tag, attrs=attrs, rect=BOX, children=children)


def _p(text: str) -> Node:
    return _el("p", Node("#text", text=text, rect=BOX))


def _story(headline: str, sentence: str, paragraphs: int, *, wrapped: bool) -> tuple[Node, ...]:
    hero = _el("div", _el("h1", Node("#text", text=headline, rect=BOX)), **{"class": "hero"})
    main = _el("main", *(_p(f"{sentence} Part {n}.") for n in range(paragraphs)))
    return (_el("div", hero, main),) if wrapped else (hero, main)


def _snapshot(*parts: Node) -> PageSnapshot:
    head = Node(
        "head",
        children=(
            Node("meta", {"property": "og:type", "content": "article"}),
            Node("meta", {"property": "og:title", "content": "Harbour cranes | News"}),
        ),
    )
    root = Node("html", children=(head, _el("body", _el("div", *parts))))
    later = "https://news.example/2026/11/19/rail-freight/"
    return PageSnapshot(
        url=URL, final_url=later, root=root, http_status=200, title="Rail freight | News"
    )


def test_a_longer_appended_story_does_not_replace_the_page() -> None:
    page = _snapshot(
        *_story("Harbour cranes", OWN, 4, wrapped=False),
        *_story("Rail freight", NEXT, 9, wrapped=True),
    )
    document = from_snapshot(page, ScrapeOptions())
    assert OWN in document.markdown and NEXT not in document.markdown
    assert "Rail freight" not in document.markdown
    assert document.title == "Harbour cranes | News"


def test_a_second_region_without_its_own_headline_or_a_nested_one_stays() -> None:
    # A second main region with no headline of its own is not another page.
    plain = _el("div", _el("main", _p(OWN)), _el("div", _el("main", _p(NEXT))))
    assert prune_appended_pages(plain)[1] == 0
    nested = _el("main", _p(OWN), _el("div", _el("h1"), _el("main", _p(NEXT))))
    assert prune_appended_pages(nested)[1] == 0
    single = _el("div", *_story("Harbour cranes", OWN, 2, wrapped=False))
    assert prune_appended_pages(single)[1] == 0


def test_an_empty_region_before_the_story_is_not_the_page() -> None:
    # AP News marks its header strip `role=main` before the story's own region.
    strip = _el("div", _el("div", role="main"), **{"class": "header"})
    page = _el("div", strip, _el("section", *_story("Harbour cranes", OWN, 4, wrapped=True)))
    assert prune_appended_pages(page)[1] == 0
    # A frame is another document: its regions are not the page's.
    frame = Node("#document", frame_url="https://embed.example/", rect=BOX, children=(
        _el("main", _p(NEXT)), _el("div", _el("h1"), _el("main", _p(NEXT)))
    ))  # fmt: skip
    assert prune_appended_pages(_el("div", _el("main", _p(OWN)), frame))[1] == 0
