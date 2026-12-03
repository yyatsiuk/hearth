"""Reader defects reported by research agents on 2026-11-16, each on a synthetic page.

Every page here is a small hand-written copy of the structure that failed on the live site.
"""

from hearth.engine.adapters.common import html_markdown
from hearth.engine.extract.distiller import distill
from hearth.engine.extract.markdown import to_markdown
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect
from hearth.models import ScrapeOptions

_COLUMN = Rect(200, 100, 800, 400)
_UNRENDERED = Rect(0, 0, 0, 0)  # What Chrome reports for content inside a closed <details>.


def _node(tag: str, text: str = "", *children: Node, rect: Rect = _COLUMN, **attrs: str) -> Node:
    style = {"position": attrs.pop("position")} if "position" in attrs else {}
    parts = ((Node(tag="#text", text=text, rect=rect),) if text else ()) + children
    return Node(tag=tag, attrs=attrs, rect=rect, styles=style, children=parts)


def _markdown(*nodes: Node, images: bool = False) -> str:
    snapshot = PageSnapshot(
        url="https://example.com/post",
        final_url="https://example.com/post",
        root=_node("body", "", *nodes),
    )
    return to_markdown(distill(snapshot).tree, ScrapeOptions(include_images=images))


def _closed(tag: str, text: str = "", *children: Node, **attrs: str) -> Node:
    return _node(tag, text, *children, rect=_UNRENDERED, **attrs)


def test_table_of_links_inside_closed_details_is_kept() -> None:
    # A results table whose first column links each model is mostly link text. Inside a
    # closed <details> it has an empty box at the origin, which used to count as a rail.
    rows = [
        _closed(
            "tr",
            "",
            _closed("td", "", _closed("a", f"org/reranker-model-{size}", href=f"/org/m-{size}")),
            _closed("td", score),
        )
        for size, score in (("17m", "0.55"), ("32m", "0.57"), ("68m", "0.59"), ("150m", "0.60"))
    ]
    header = _closed("tr", "", _closed("th", "Reranker"), _closed("th", "NDCG"))
    output = _markdown(
        _node("h2", "Results"),
        _node("p", "The plot shows every model against six embedders. " * 6),
        _node(
            "details",
            "",
            _node("summary", "Full table of results (click to expand)"),
            _closed("p", "Mean NDCG@10 over the 6 embedder pairings."),
            _closed("div", "", _closed("table", "", header, *rows), **{"class": "overflow-auto"}),
        ),
    )

    assert "Mean NDCG@10 over the 6 embedder pairings." in output
    assert "| Reranker | NDCG |" in output
    assert "| [org/reranker-model-150m](https://example.com/org/m-150m) | 0.60 |" in output


def test_fixed_cookie_consent_dialog_is_not_content() -> None:
    # Cookiebot's dialog is a fixed <div role="region"> with its name only inside longer ids.
    # It held 40% of the page's text, which pushed <main> under the share that selects it.
    consent = _node(
        "div",
        "",
        _node("div", "This website uses cookies", id="CybotCookiebotDialogBodyContentTitle"),
        _node("div", "We use cookies to track post-clicks and share data with partners. " * 8),
        rect=Rect(0, 600, 1280, 300),
        position="fixed",
        id="CybotCookiebotDialog",
        role="region",
    )
    article = _node(
        "main",
        "",
        _node("h1", "Analyses of multiple evidence combination"),
        _node("p", "Combining the results of several retrieval runs improves effectiveness. " * 6),
    )

    output = _markdown(consent, article)

    assert output.startswith("# Analyses of multiple evidence combination")
    assert "cookies" not in output


def test_inline_cookie_declaration_stays_content() -> None:
    # A privacy page's own cookie table is the article, not an overlay.
    output = _markdown(
        _node("h1", "Cookie policy"),
        _node(
            "div",
            "",
            _node("p", "The declaration below lists every cookie this site stores. " * 6),
            **{"class": "CookieDeclaration"},
        ),
    )

    assert "lists every cookie this site stores" in output


def test_empty_table_rows_are_omitted() -> None:
    # A side-by-side diff of an added file has one blank left-hand row per added line.
    def row(*cells: str) -> Node:
        return _node("tr", "", *(_node("td", cell) for cell in cells))

    blanks = [row("", "") for _ in range(40)]
    output = _markdown(
        _node("p", "LICENSE ADDED"),
        _node("table", "", row("", "@@ -0,0 +1,2 @@"), *blanks),
        _node("table", "", row("1", "Apache License"), row("", ""), row("2", "Version 2.0")),
    )

    assert output == (
        "LICENSE ADDED\n\n"
        "| @@ -0,0 +1,2 @@ |\n| --- |\n\n"
        "| 1 | Apache License |\n| --- | --- |\n| 2 | Version 2.0 |"
    )


def _cell(tag: str, text: str, rule: str = "", span: int = 1) -> str:
    classes = "ltx_td" + (f" ltx_border_{rule}" if rule else "")
    colspan = f' colspan="{span}"' if span > 1 else ""
    return f'<{tag} class="{classes}"{colspan}>{text}</{tag}>'


def _latexml(*rows: str) -> str:
    body = "".join(f'<tr class="ltx_tr">{row}</tr>' for row in rows)
    return html_markdown(f'<table class="ltx_tabular"><tbody>{body}</tbody></table>', "")


def test_latexml_two_row_header_becomes_one_header_row() -> None:
    # arXiv 2405.07920 Table 1: \toprule, a group row, \cmidrule, a column row, \midrule.
    output = _latexml(
        _cell("th", "Model", "tt")
        + _cell("td", "BM25", "tt", 2)
        + _cell("td", "ColBERTv2", "tt", 2),
        _cell("th", "")
        + "".join(_cell("td", name, "t") for name in ("DL 19", "DL 20", "DL 19", "DL 20")),
        _cell("th", "First Stage", "t")
        + "".join(_cell("td", value, "t") for value in ("0.480", "0.494", "0.732", "0.724")),
        _cell("th", "RankGPT-4")
        + "".join(_cell("td", value) for value in ("0.713", "0.713", "0.766", "0.793")),
    )

    assert output == (
        "| Model | BM25 / DL 19 | BM25 / DL 20 | ColBERTv2 / DL 19 | ColBERTv2 / DL 20 |\n"
        "| --- | --- | --- | --- | --- |\n"
        "| First Stage | 0.480 | 0.494 | 0.732 | 0.724 |\n"
        "| RankGPT-4 | 0.713 | 0.713 | 0.766 | 0.793 |"
    )


def test_latexml_header_without_rule_on_its_second_row_is_joined() -> None:
    # arXiv 2304.09542 Table 4: the unit row sits under the header with no rule between.
    output = _latexml(
        _cell("td", "", "tt") + _cell("td", "DL19", "tt") + _cell("td", "DL20", "tt"),
        _cell("td", "Method") + _cell("td", "nDCG@1/5/10") + _cell("td", "nDCG@1/5/10"),
        _cell("td", "curie-001", "t") + _cell("td", "39.53", "t") + _cell("td", "41.98", "t"),
    )

    assert output.splitlines()[0] == "| Method | DL19 / nDCG@1/5/10 | DL20 / nDCG@1/5/10 |"
    assert output.splitlines()[2] == "| curie-001 | 39.53 | 41.98 |"


def test_latexml_single_header_row_keeps_data_rows_apart() -> None:
    ruled = _latexml(
        _cell("td", "Method", "tt") + _cell("td", "nDCG@10", "tt"),
        _cell("td", "BM25", "t") + _cell("td", "33.33", "t"),
        _cell("td", "monoT5", "t") + _cell("td", "83.33", "t"),
    )
    # No rule under the header at all: the second row is data, never a second header.
    unruled = _latexml(
        _cell("td", "Number of questions", "tt") + _cell("td", "21", "tt"),
        _cell("td", "Number of passages") + _cell("td", "420"),
        _cell("td", "Average words", "t") + _cell("td", "149", "t"),
    )

    # Complete rows of words under a complete header are data too (a question table whose
    # first rule comes after two rows).
    words = _latexml(
        _cell("td", "Domain", "tt") + _cell("td", "Question", "tt"),
        _cell("td", "Sport") + _cell("td", "Where did the striker go?"),
        _cell("td", "Film", "t") + _cell("td", "Who directed the sequel?", "t"),
    )

    assert words.splitlines()[0] == "| Domain | Question |"
    assert words.splitlines()[2] == "| Sport | Where did the striker go? |"
    assert ruled.splitlines()[0] == "| Method | nDCG@10 |"
    assert ruled.splitlines()[2] == "| BM25 | 33.33 |"
    assert unruled.splitlines()[0] == "| Number of questions | 21 |"
    assert unruled.splitlines()[2] == "| Number of passages | 420 |"


def test_large_figure_with_a_short_alt_keeps_its_label() -> None:
    # A card section whose whole body is one chart ("hs-rerank-1 benchmarks") came back empty.
    chart = Node(
        tag="img",
        attrs={"src": "/assets/benchmarks.png", "alt": "Model benchmarks"},
        rect=Rect(200, 300, 1196, 654),
    )
    logo = Node(
        tag="img", attrs={"src": "/logo.svg", "alt": "Acme logo"}, rect=Rect(200, 20, 56, 52)
    )

    banner = Node(
        tag="img", attrs={"src": "/ads/1.png", "alt": "Sponsor Ad"}, rect=Rect(200, 900, 728, 180)
    )

    output = _markdown(
        _node("p", "", logo),
        _node("h2", "Evaluation"),
        _node("p", "", chart),
        _node("h2", "Usage"),
        _node("p", "Install the package and call rank with a query and documents. " * 4),
        _node("p", "", _node("a", "", banner, href="https://ads.example/click")),
    )

    assert "## Evaluation\n\n[Image: Model benchmarks]\n\n## Usage" in output
    # An icon-sized logo and a banner that is a link are not figures of the text.
    assert "Acme logo" not in output and "Sponsor Ad" not in output


def test_latexml_marked_numbers_and_double_rules_end_the_header() -> None:
    # Result cells carry marks ("85.3*", "85.3±0.2", "**85.3**"); they are still data.
    marked = _latexml(
        _cell("td", "", "tt") + _cell("td", "Acc", "tt"),
        _cell("td", "Baseline") + _cell("td", "85.3*"),
        _cell("td", "Ours", "t") + _cell("td", "88.1", "t"),
    )
    # \hline\hline under the header is a double rule on the first data row.
    doubled = _latexml(
        _cell("td", "Method", "tt") + _cell("td", "Acc", "tt") + _cell("td", "", "tt"),
        _cell("td", "Baseline", "tt") + _cell("td", "85.3±0.2", "tt") + _cell("td", "F1", "tt"),
        _cell("td", "Ours", "t") + _cell("td", "88.1", "t") + _cell("td", "90.2", "t"),
    )

    assert marked.splitlines() == [
        "|  | Acc |",
        "| --- | --- |",
        "| Baseline | 85.3\\* |",
        "| Ours | 88.1 |",
    ]
    assert doubled.splitlines()[0] == "| Method | Acc |  |"
    assert doubled.splitlines()[2] == "| Baseline | 85.3±0.2 | F1 |"
