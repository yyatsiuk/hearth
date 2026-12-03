from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from hearth.engine.document.assemble import from_snapshot
from hearth.engine.snapshot import page as snapshot
from hearth.engine.snapshot.articles import ArticleHistory, remember_articles, restore_articles
from hearth.engine.snapshot.dom import text_content
from hearth.engine.snapshot.page import Node, Rect
from hearth.models import ScrapeOptions


def test_article_history_keeps_only_laid_out_text_from_deferred_subtrees() -> None:
    box = Rect(0, 0, 100, 100)
    article = Node(
        "article",
        {"id": "post"},
        rect=box,
        styles={"content-visibility": "auto"},
        children=(
            Node("p", children=(Node("#text", text="Observed reply", rect=box),)),
            Node("p", children=(Node("#text", text="Unrendered secret"),)),
        ),
    )
    second = Node("article", {"id": "second"}, "Another reply", rect=box)
    root = Node("#document", children=(article, second), backend_node_id=1)
    history = remember_articles(root, ArticleHistory())
    assert "Observed reply" in text_content(history.articles[0])
    assert "Unrendered secret" not in text_content(history.articles[0])


def test_article_history_preserves_line_breaks_and_empty_table_cells() -> None:
    box = Rect(0, 0, 100, 100)
    paragraph = Node(
        "p",
        rect=box,
        children=(
            Node("#text", text="First", rect=box),
            Node("br", rect=Rect(50, 0, 0, 20)),
            Node("#text", text="Second", rect=box),
        ),
    )
    table = Node(
        "table",
        rect=box,
        children=(
            Node(
                "tr",
                rect=box,
                children=tuple(
                    Node("th", rect=box, children=(Node("#text", text=c, rect=box),)) for c in "ABC"
                ),
            ),
            Node(
                "tr",
                rect=box,
                children=tuple(
                    Node("td", rect=box, children=(Node("#text", text=c, rect=box),) if c else ())
                    for c in ("1", "", "3")
                ),
            ),
        ),
    )
    article = Node("article", {"id": "post"}, rect=box, children=(paragraph, table))
    second = Node("article", {"id": "second"}, "Another reply", rect=box)
    root = Node("#document", children=(article, second), backend_node_id=1)
    history = remember_articles(root, ArticleHistory())
    retained = snapshot.PageSnapshot(
        "https://example.com", "https://example.com", history.articles[0]
    )
    markdown = from_snapshot(retained, ScrapeOptions(mode="full")).markdown
    assert "First\nSecond" in markdown
    assert "| 1 |  | 3 |" in markdown


def test_partial_deferred_article_does_not_erase_previously_observed_body() -> None:
    box = Rect(0, 0, 100, 100)
    heading = Node("h2", rect=box, children=(Node("#text", text="Reply", rect=box),))
    body = Node(
        "div",
        styles={"content-visibility": "auto"},
        children=(Node("#text", text="Previously observed body", rect=box),),
    )
    article = Node("article", {"id": "post"}, rect=box, children=(heading, body))
    second = Node("article", {"id": "second"}, "Another reply", rect=box)
    root = Node("#document", children=(article, second), backend_node_id=1)
    history = remember_articles(root, ArticleHistory())
    deferred = replace(body, children=(replace(body.children[0], rect=None),))
    partial = replace(root, children=(replace(article, children=(heading, deferred)),))
    history = remember_articles(partial, history)
    final = replace(root, children=(Node("div", {"id": "post"}),))
    assert "Previously observed body" in text_content(restore_articles(final, history))


@pytest.mark.parametrize("hidden_styles", [{"display": "none"}, {}])
def test_partial_article_accepts_newly_rendered_body_despite_unrendered_hidden_text(
    hidden_styles: dict[str, str],
) -> None:
    box = Rect(0, 0, 100, 100)
    heading = Node("h2", rect=box, children=(Node("#text", text="Reply", rect=box),))
    body = Node("#text", text="Newly observed body")
    hidden = Node("p", styles=hidden_styles, children=(Node("#text", text="Hidden secret"),))
    article = Node(
        "article",
        {"id": "post"},
        rect=box,
        styles={"content-visibility": "auto"},
        children=(heading, body, hidden),
    )
    second = Node("article", {"id": "second"}, "Another reply", rect=box)
    root = Node("#document", children=(article, second), backend_node_id=1)
    history = remember_articles(root, ArticleHistory())
    rendered = replace(article, children=(heading, replace(body, rect=box), hidden))
    history = remember_articles(replace(root, children=(rendered, second)), history)
    final = replace(root, children=(Node("div", {"id": "post"}),))
    text = text_content(restore_articles(final, history))
    assert "Newly observed body" in text
    assert "Hidden secret" not in text


def test_article_history_does_not_cross_a_document_navigation() -> None:
    article = Node("article", {"id": "post"}, "Public reply", rect=Rect(0, 0, 100, 100))
    second = Node("article", {"id": "second"}, "Another reply", rect=Rect(0, 100, 100, 100))
    original = Node("#document", children=(article, second), backend_node_id=1)
    history = remember_articles(original, ArticleHistory())
    assert len(history.articles) == 2
    navigated = Node("#document", children=(Node("div", {"id": "post"}),), backend_node_id=2)
    assert not remember_articles(navigated, history).articles
    assert restore_articles(navigated, history) is navigated


@pytest.mark.parametrize("depth", [0, 125])
async def test_capture_marks_restored_visibility_and_bounds_combined_depth(
    depth: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    box = Rect(200, 200, 600, 100)
    body = Node(
        "p",
        rect=box,
        styles={"opacity": "0"},
        backend_node_id=42,
        children=(Node("#text", text="Retained reply", rect=box),),
    )
    for _ in range(8):
        body = Node("div", rect=box, children=(body,))
    article = Node("article", {"id": "post"}, rect=box, children=(body,))
    root = Node("div", {"id": "post"}, rect=box)
    for _ in range(depth):
        root = Node("div", rect=box, children=(root,))
    root = Node("#document", children=(root,), backend_node_id=1)
    source = snapshot.PageSnapshot("https://example.com", "https://example.com", root)
    monkeypatch.setattr(snapshot, "decode_snapshot", lambda *args, **kwargs: source)

    async def send(method: str, params: object = None) -> dict:
        if method == "DOMSnapshot.captureSnapshot":
            return {}
        assert method == "Page.getLayoutMetrics"
        return {"layoutViewport": {"clientWidth": 1280, "clientHeight": 900}}

    session = SimpleNamespace(send=send, detach=AsyncMock())
    page = SimpleNamespace(
        context=SimpleNamespace(new_cdp_session=AsyncMock(return_value=session)),
        url=source.url,
        main_frame=object(),
        frames=[],
    )
    result = await snapshot.capture(
        page,
        source.url,
        seen_visible=frozenset({42}),
        observed_articles=ArticleHistory((article,), document_id=1),
    )
    assert "Retained reply" in from_snapshot(result, ScrapeOptions(mode="full")).markdown
    assert snapshot.PageSnapshot.from_json(result.to_json()) == result
