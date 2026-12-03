"""Lists of links to other pages of the site, set beside the text column, are chrome.

forum-blind-sd-tips, 2026-11-19: "Most Read" and "Hot in Software Engineering" sat in a
right column beside the thread. The forum, its threads and its lists here are made up.
"""

from hearth.engine.document.assemble import from_snapshot
from hearth.engine.extract.side_lists import prune_side_lists
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect
from hearth.models import ScrapeOptions

URL = "https://forum.example/post/caching-advice-k2"
POST = "I keep a write-through cache in front of the ledger and wonder whether it is worth it."
REPLY = "A write-through cache only pays off when reads outnumber writes by a wide margin here."
TITLES = (
    "Which queue should a small team run in production",
    "How do you size a connection pool for bursts",
    "Is a read replica enough for reporting queries",
    "What made your last migration take twice as long",
)


def _text(text: str, box: Rect) -> Node:
    return Node("#text", text=text, rect=box)


def _el(tag: str, box: Rect, *children: Node, **attrs: str) -> Node:
    return Node(tag, attrs=attrs, rect=box, children=children)


def _column(x: float, y: float = 100) -> Node:
    """The thread: a post and replies, one reply linking other threads in its own text."""
    box = Rect(x, y, 1200, 3000)
    paragraphs = [_el("p", box, _text(POST, box))]
    paragraphs += [_el("p", box, _text(f"{REPLY} Reply {n}.", box)) for n in range(8)]
    links = [
        _el("li", box, _el("a", box, _text(title, box), href=f"/post/linked-{n}"))
        for n, title in enumerate(TITLES[:3])
    ]
    paragraphs.append(_el("ul", box, *links))
    return _el("div", box, *paragraphs, **{"class": "thread"})


def _side(
    x: float, labels: tuple[str, ...], heading: str = "Most Read", host: str = "", card: str = ""
) -> Node:
    box = Rect(x, 100, 600, 700)
    cards = [
        _el("a", box, _text(f"{card}{label}", box), href=f"{host}/post/side-{n}")
        for n, label in enumerate(labels)
    ]
    return _el("div", box, _el("h2", box, _text(heading, box)), *cards, **{"class": "p-4"})


def _page(*columns: Node) -> PageSnapshot:
    page = Rect(0, 0, 2540, 3200)
    root = _el("html", page, _el("body", page, _el("div", page, *columns)))
    return PageSnapshot(
        url=URL,
        final_url=URL,
        root=root,
        http_status=200,
        title="Caching advice",
        viewport=(2540, 1800),
    )


def _removed(*columns: Node) -> int:
    snapshot = _page(*columns)
    return prune_side_lists(snapshot.root, snapshot, URL)[1]


def _read(*columns: Node) -> str:
    return from_snapshot(_page(*columns), ScrapeOptions()).markdown


def test_a_list_of_other_threads_beside_the_thread_is_removed() -> None:
    markdown = _read(_column(560), _side(1892, TITLES, card="Career 2d 5053 "))
    assert "Most Read" not in markdown and TITLES[3] not in markdown
    # The thread stays whole, its own list of other threads included.
    assert POST in markdown and "Reply 7." in markdown
    assert all(title in markdown for title in TITLES[:3])
    # Beside on the left too.
    assert _removed(_side(0, TITLES), _column(700)) == 1


def test_lists_that_are_not_other_pages_titles_stay() -> None:
    # Short labels beside the text (a crate's categories) are facts about the page.
    assert _removed(_column(560), _side(1892, ("Encoding", "Parsing", "No std", "Serde"))) == 0
    # Links to other sites are not the site's own pages.
    assert _removed(_column(560), _side(1892, TITLES, host="https://other.example")) == 0
    # Two links are not a list.
    assert _removed(_column(560), _side(1892, TITLES[:2])) == 0


def test_a_list_inside_or_across_the_text_column_stays() -> None:
    # The same list below the thread, in its column, is not beside it.
    below = _el("div", Rect(560, 3200, 1200, 700), *_side(560, TITLES).children)
    assert _removed(_el("div", Rect(560, 100, 1200, 3800), _column(560), below)) == 0
    # A list that overlaps the column's span is not beside it.
    assert _removed(_column(560), _side(1700, TITLES)) == 0
