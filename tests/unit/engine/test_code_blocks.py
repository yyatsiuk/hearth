"""Unit tests for general code-block, diff, editor-field, hidden-notice and code-heading rules.

Every rule is tested on a small invented HTML or snapshot fixture alongside a second snippet
where the rule must not trigger. Both the rendered-snapshot path and the plain-HTTP path are
exercised.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from hearth.answers.passages.select import select
from hearth.engine.direct.client import RawResource
from hearth.engine.extract.distiller import distill
from hearth.engine.extract.markdown import to_markdown
from hearth.engine.http_first.extract import read_plain
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect, decode_snapshot
from hearth.models import ScrapeOptions
from hearth.output.sections import heading, sections

URL = "https://docs.example.test/reference"
BOX = Rect(200, 100, 700, 400)
PROSE = (
    "<p>Reference overview explaining the type constraints, ownership semantics, error cases "
    "and usage guidelines for callers integrating this interface in production code.</p>" * 3
)


def n(
    tag: str,
    text: str = "",
    *children: Node | str,
    styles: dict[str, str] | None = None,
    rect: Rect | None = BOX,
    input_value: str | None = None,
    **attrs: str,
) -> Node:
    built = tuple(
        Node(tag="#text", text=child, rect=rect) if isinstance(child, str) else child
        for child in children
    )
    parts = ((Node(tag="#text", text=text, rect=rect),) if text else ()) + built
    return Node(
        tag=tag,
        attrs=attrs,
        rect=rect,
        styles=styles or {},
        children=parts,
        input_value=input_value,
    )


def md(*nodes: Node) -> str:
    snap = PageSnapshot(url=URL, final_url=URL, root=n("body", "", *nodes))
    return to_markdown(distill(snap).tree, ScrapeOptions())


def plain_md(body: str) -> str:
    html = (
        f"<!doctype html><html><head><title>Ref</title></head>"
        f"<body><main>{body}</main></body></html>"
    )
    raw = RawResource(
        URL,
        URL,
        200,
        {"content-type": "text/html; charset=utf-8"},
        html.encode(),
        datetime.now(UTC),
    )
    return read_plain(raw, ScrapeOptions()).markdown


# ---------------------------------------------------------------------------
# Item 1: Code examples arrive as fenced blocks (nested sections, tables, lines, block <code>)
# ---------------------------------------------------------------------------


def test_section_collection_lists_keep_headings_and_fences_at_column_zero() -> None:
    html = (
        PROSE + '<ul class="details-list"><li><section><h2>Method Details</h2>'
        '<ul class="member-list"><li><section><h3>compute</h3>'
        "<p>Memoize a value on first lookup:</p>"
        "<pre> <code>\n cache.compute(key, k -&gt; build(k));\n </code></pre>"
        "</section></li></ul></section></li></ul>"
    )
    output = plain_md(html)
    assert "### compute\n" in output
    assert "```\n cache.compute(key, k -> build(k));\n```" in output
    # Passage selection keeps the whole fenced block intact rather than stripping the fence.
    excerpts = select(output, "compute memoize lookup", 4000)
    assert excerpts is not None
    assert "```\n cache.compute(key, k -> build(k));\n```" in excerpts.text

    # Negative: an ordinary nested bullet list still indents as nested bullets.
    bullets = plain_md(PROSE + "<ul><li>Outer<ul><li>Inner item</li></ul></li></ul>")
    assert "- Outer\n  - Inner item" in bullets


def test_syntax_highlighter_table_of_token_code_spans_becomes_one_fenced_block() -> None:
    html = (
        PROSE + '<div class="syntaxhighlighter nogutter sql"><table><tbody><tr><td class="code">'
        '<div class="container">'
        '<div class="line number1"><code class="sql keyword">SELECT</code></div>'
        '<div class="line number2"><code class="sql spaces">&nbsp;&nbsp;</code>'
        '<code class="sql color2">COUNT</code><code class="sql plain">(user_id) </code>'
        '<code class="sql keyword">AS</code> <code class="sql plain">total</code></div>'
        '<div class="line number3"><code class="sql keyword">FROM</code> '
        '<code class="sql plain">orders;</code></div>'
        "</div></td></tr></tbody></table></div>"
    )
    output = plain_md(html)
    assert ("```sql\nSELECT\n  COUNT(user_id) AS total\nFROM orders;\n```") in output

    # Negative: a numbered data table with inline <code> stays a Markdown table.
    data_table = plain_md(
        PROSE + "<table><tr><th>#</th><th>Step</th></tr>"
        "<tr><td>1</td><td>Run <code>init</code></td></tr>"
        "<tr><td>2</td><td>Run <code>build</code></td></tr></table>"
    )
    assert "| 1 | Run `init` |" in data_table
    assert "```" not in data_table


def test_multi_row_code_table_drops_line_numbers_and_joins_lines() -> None:
    html = (
        PROSE + '<table class="highlighttable"><tbody>'
        '<tr><td class="hljs-ln-numbers">1</td><td class="hljs-ln-code">let a = 1;</td></tr>'
        '<tr><td class="hljs-ln-numbers">2</td><td class="hljs-ln-code">  let b = 2;</td></tr>'
        "</tbody></table>"
    )
    assert "```\nlet a = 1;\n  let b = 2;\n```" in plain_md(html)


def test_block_code_line_list_and_wrapper_language_propagation() -> None:
    block_code = md(
        n(
            "code",
            "x = 1\ny = 2",
            styles={"display": "block"},
            **{"class": "language-python"},
        )
    )
    assert block_code == "```python\nx = 1\ny = 2\n```"

    line_list = plain_md(PROSE + '<ol class="linenums"><li>first = 1</li><li>second = 2</li></ol>')
    assert "```\nfirst = 1\nsecond = 2\n```" in line_list

    wrapped = plain_md(
        PROSE + '<div class="language-json"><button class="copy">Copy</button>'
        '<span class="lang">json</span><pre><code>{"ok": true}</code></pre></div>'
        '<pre class="brush: sql; title: ; notranslate">SELECT 1;</pre>'
    )
    assert '```json\n{"ok": true}\n```' in wrapped
    assert "```sql\nSELECT 1;\n```" in wrapped
    assert "\njson\n" not in wrapped

    # Negative: inline <code> in prose, linked paths and bullet lists of <code> stay inline.
    inline = md(
        n("p", "Call ", n("code", "alpha"), " or ", n("code", "beta"), "."),
        n("a", "", n("code", "/v1/ping", styles={"display": "block"}), href="/ping"),
        n("ul", "", n("li", "", n("code", "alpha")), n("li", "", n("code", "beta"))),
    )
    assert "```" not in inline
    assert "Call `alpha` or `beta`." in inline
    assert "- `alpha`\n- `beta`" in inline


# ---------------------------------------------------------------------------
# Item 2: Added and removed lines inside code blocks keep +/- diff markers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "snippet"),
    [
        (
            "shiki",
            '<div class="language-json"><pre class="shiki has-diff"><code>'
            '<span class="line">{</span>\n'
            '<span class="line diff remove">  "pkg": "1.0"</span>\n'
            '<span class="line diff add">  "pkg": "2.0"</span>\n'
            '<span class="line">}</span></code></pre></div>',
        ),
        (
            "expressive-code",
            '<pre data-language="json"><code>'
            '<div class="ec-line">{</div>'
            '<div class="ec-line highlight del">  "pkg": "1.0"</div>'
            '<div class="ec-line highlight ins">  "pkg": "2.0"</div>'
            '<div class="ec-line">}</div></code></pre>',
        ),
        (
            "rehype-prism-plus",
            '<pre><code class="language-json">'
            '<div class="code-line line-number">{</div>'
            '<div class="code-line line-number deleted">  "pkg": "1.0"</div>'
            '<div class="code-line line-number inserted">  "pkg": "2.0"</div>'
            '<div class="code-line line-number">}</div></code></pre>',
        ),
        (
            "docusaurus-magic",
            '<pre><code class="language-json">'
            '<span class="token-line">{</span>\n'
            '<span class="token-line code-block-diff-remove-line">  "pkg": "1.0"</span>\n'
            '<span class="token-line code-block-diff-add-line">  "pkg": "2.0"</span>\n'
            '<span class="token-line">}</span></code></pre>',
        ),
        (
            "html-del-ins",
            '<pre><code class="language-json">{\n'
            '<del>  "pkg": "1.0"</del>\n'
            '<ins>  "pkg": "2.0"</ins>\n'
            "}</code></pre>",
        ),
    ],
)
def test_diff_line_conventions_emit_diff_fence_and_prefixes(name: str, snippet: str) -> None:
    output = plain_md(PROSE + snippet)
    expected = '```diff\n  {\n-   "pkg": "1.0"\n+   "pkg": "2.0"\n  }\n```'
    assert expected in output, f"failed for convention {name}: {output!r}"


@pytest.mark.parametrize(
    "snippet",
    [
        '<pre><code><span class="gd">- old()</span>\n<span class="gi">+ new()</span></code></pre>',
        (
            '<pre><code><span class="hljs-deletion">- old()</span>\n'
            '<span class="hljs-addition">+ new()</span></code></pre>'
        ),
        (
            '<pre><code class="language-diff"><span class="deleted-sign">- old()</span>\n'
            '<span class="inserted-sign">+ new()</span></code></pre>'
        ),
    ],
)
def test_already_signed_diff_lexers_do_not_double_prefixes(snippet: str) -> None:
    output = plain_md(PROSE + snippet)
    assert "```diff\n- old()\n+ new()\n```" in output
    assert "- - old()" not in output and "+ + new()" not in output


def test_non_diff_highlights_and_inline_edits_do_not_become_diff_blocks() -> None:
    highlighted = plain_md(
        PROSE + '<pre><code class="language-js">'
        '<span class="line highlighted">const a = 1;</span>\n'
        '<span class="line theme-code-block-highlighted-line">const b = 2;</span>\n'
        '<div class="ec-line highlight mark">const c = 3;</div>'
        "</code></pre>"
    )
    assert "```js\n" in highlighted
    assert "```diff" not in highlighted
    assert "- const" not in highlighted and "+ const" not in highlighted

    inline_del = plain_md(
        PROSE + '<pre><code class="language-js">let x = <del>1</del> + 2;</code></pre>'
    )
    assert "```js\nlet x = 1 + 2;\n```" in inline_del


# ---------------------------------------------------------------------------
# Item 3: Interface text inside/beside code containers is not code
# ---------------------------------------------------------------------------


def test_toggles_playground_bars_and_action_links_are_excluded_from_code_blocks() -> None:
    rust_like = plain_md(
        PROSE + "<pre><code>pub trait Walk {\n"
        '<details class="toggle"><summary class="hideme"><span>Show 12 methods</span></summary>'
        '    fn <a class="fn" href="#next">next</a>(&amp;mut self);\n'
        "</details>}</code></pre>"
    )
    assert "Show 12 methods" not in rust_like
    assert "```\npub trait Walk {\n    fn next(&mut self);\n}\n```" in rust_like

    playground = plain_md(
        PROSE + '<pre class="codeblock-buttons">'
        '<div class="codeblock-button-wrapper"><button aria-expanded="false">Expand</button></div>'
        '<div class="CodeMirror-code">'
        '<pre class="CodeMirror-line">fun main() {}</pre>'
        '<pre class="CodeMirror-line">\u200b</pre>'
        '<pre class="CodeMirror-line">fun done() {}</pre>'
        "</div>"
        '<div class="compiler-info" data-nosnippet="">'
        '<a class="compiler-info__open-editor-link" href="https://play.example/">'
        "Open in Playground</a>"
        "<span>Target: JVM</span><span>Running on v.2.0</span>"
        "</div>"
        '<a class="tm-button code-explainer__link" href="https://explain.example/">Explain</a>'
        "</pre>"
    )
    assert "Open in Playground" not in playground
    assert "Target: JVM" not in playground
    assert "Explain" not in playground
    assert "Expand" not in playground
    assert "\u200b" not in playground
    assert "fun main() {}\n\nfun done() {}" in playground

    # Negative: code cross-reference links, clickable API tokens, and outer <details><summary> stay.
    kept = md(
        n(
            "details",
            "",
            n("summary", "Worked example"),
            n(
                "pre",
                "",
                n(
                    "code",
                    "curl -u ",
                    n("span", "sk_test_123", role="button"),
                    " ",
                    n("a", "endpoint", href="/api#ep", **{"class": "reference internal"}),
                ),
            ),
        )
    )
    assert "<summary>Worked example</summary>" in kept
    assert "```\ncurl -u sk_test_123 endpoint\n```" in kept


# ---------------------------------------------------------------------------
# Item 4: Example code held in <textarea> or contenteditable vs ordinary forms
# ---------------------------------------------------------------------------


def test_documentation_textarea_and_contenteditable_code_emit_fences() -> None:
    go_example = md(
        n(
            "details",
            "",
            n("summary", "Example"),
            n(
                "textarea",
                "",
                input_value='package main\nfunc main() { println("hi") }\n',
                styles={"white-space": "pre"},
                spellcheck="false",
                **{"class": "Documentation-exampleCode code"},
            ),
            n("pre", "Output:\nhi\n"),
        )
    )
    assert '```\npackage main\nfunc main() { println("hi") }\n```' in go_example
    assert go_example.index("package main") < go_example.index("Output:")

    cm6 = md(
        n(
            "div",
            "",
            n("div", "", n("div", "1"), n("div", "2"), **{"class": "cm-gutters"}),
            n(
                "div",
                "",
                n("div", "const a = 1;", styles={"display": "block"}, **{"class": "cm-line"}),
                n("div", "export default a;", styles={"display": "block"}, **{"class": "cm-line"}),
                contenteditable="true",
                spellcheck="false",
                **{
                    "class": "cm-content",
                    "role": "textbox",
                    "data-language": "javascript",
                    "aria-label": "Code Editor for App.js",
                },
            ),
            **{"class": "cm-scroller"},
        )
    )
    assert cm6 == "```javascript\nconst a = 1;\nexport default a;\n```"


def test_ordinary_form_textareas_and_reply_boxes_stay_out_of_content() -> None:
    forms = md(
        n("p", "Article body text."),
        n(
            "form",
            "",
            n("textarea", "search query", name="q", placeholder="Search docs..."),
            action="/search",
        ),
        n(
            "form",
            "",
            n("textarea", "Great post!", name="comment"),
            n("button", "Post", type="submit"),
        ),
        n("div", "", n("textarea", "Add dark mode", **{"aria-label": "Feedback"})),
        n("textarea", "loading...", rect=None, **{"class": "bib-citation-content"}),
        n(
            "div",
            "",
            n("p", "My draft reply"),
            contenteditable="true",
            role="textbox",
            **{"aria-label": "Write a reply"},
        ),
    )
    assert forms == "Article body text."


def test_cdp_snapshot_decodes_textarea_text_value_only_when_reading_controls() -> None:
    raw: dict[str, Any] = {
        "strings": ["", "#document", "BODY", "TEXTAREA", "class", "code", "package main\n"],
        "documents": [
            {
                "documentURL": 0,
                "title": 0,
                "nodes": {
                    "parentIndex": [-1, 0, 1],
                    "nodeType": [9, 1, 1],
                    "nodeName": [1, 2, 3],
                    "nodeValue": [0, 0, 0],
                    "attributes": [[], [], [4, 5]],
                    "textValue": {"index": [2], "value": [6]},
                },
                "layout": {
                    "nodeIndex": [1, 2],
                    "styles": [[], []],
                    "bounds": [[0, 0, 800, 600], [10, 10, 600, 200]],
                },
            }
        ],
    }
    with_controls = decode_snapshot(raw, url=URL, read_controls=True)
    assert with_controls.root.children[0].children[0].input_value == "package main\n"
    without_controls = decode_snapshot(raw, url=URL, read_controls=False)
    assert without_controls.root.children[0].children[0].input_value is None


# ---------------------------------------------------------------------------
# Item 5: Hidden notices stay hidden even when wrapped in <details>
# ---------------------------------------------------------------------------


def test_details_inside_display_none_subtree_stays_hidden() -> None:
    visible_badge = n("span", "Latest")
    # In CDP DOMSnapshot, display:none elements and their descendants have rect=None and styles={}.
    hidden_details = n(
        "span",
        "",
        n("span", "Latest", rect=None),
        n(
            "details",
            "",
            n("summary", "", rect=None),
            n("p", "This package is not in the latest version of its module.", rect=None),
            rect=None,
            **{"class": "tooltip"},
        ),
        rect=None,
    )
    output = md(n("div", "", visible_badge, hidden_details))
    assert "Latest" in output
    assert "not in the latest version" not in output

    # Plain HTTP hidden ancestor also keeps <details> hidden.
    plain_hidden = plain_md(
        PROSE + "<div hidden><details><summary>Warn</summary><p>Hidden warning.</p></details></div>"
    )
    assert "Hidden warning." not in plain_hidden

    # Negative: a real closed <details> (summary laid out) and <details> in a tabpanel stay visible.
    closed_real = n(
        "details",
        "",
        n("summary", "Show example"),
        n("p", "Visible closed body.", rect=None),
    )
    in_tab = n(
        "section",
        "",
        n("details", "", n("summary", "FAQ"), n("p", "Tab answer.", rect=None), rect=None),
        rect=None,
        role="tabpanel",
    )
    kept = md(closed_real, in_tab)
    assert "Visible closed body." in kept
    assert "Tab answer." in kept


# ---------------------------------------------------------------------------
# Item 6: Signatures in headings keep token order without unnecessary escapes
# ---------------------------------------------------------------------------


def test_code_heading_keeps_token_order_and_drops_unneeded_escapes() -> None:
    html = (
        PROSE + '<h4 class="code-header">fn <a href="#m">map_windows</a>'
        '&lt;F, R, const N: <a href="#u">usize</a>&gt;(self, f: F) -&gt; '
        '<a href="#w">MapWindows</a>&lt;Self, F, N&gt;'
        '<div class="where">where\n    Self: <a href="#s">Sized</a>,\n'
        '    F: <a href="#f">FnMut</a>(&amp;[Self::<a href="#i">Item</a>; '
        '<a href="#n">N</a>]) -&gt; R,</div></h4>'
    )
    output = plain_md(html)
    expected_sig = (
        "fn map_windows<F, R, const N: usize>(self, f: F) -> MapWindows<Self, F, N> "
        "where Self: Sized, F: FnMut(&[Self::Item; N]) -> R,"
    )
    assert f"#### `{expected_sig}`" in output
    parsed = sections(output)
    assert any(sec.title == f"`{expected_sig}`" for sec in parsed)

    # Negative: ordinary prose headings are not wrapped in backticks.
    prose_h = plain_md(PROSE + "<h3>Tips &amp; tricks for &lt;div&gt;</h3>")
    assert r"### Tips \& tricks for \<div\>" in prose_h


def test_section_heading_link_stripper_never_reorders_brackets_or_corrupts_code() -> None:
    # Even without class="code-header", stripping links must not match an escaped `\[`.
    raw_line = (
        r"#### F: [FnMut](https://doc.example/fn)(\&\[Self::"
        r"[Item](https://doc.example/item); [N](https://doc.example/n)\]) -\> R"
    )
    parsed = heading(raw_line)
    assert parsed == (4, r"F: FnMut(\&\[Self::Item; N\]) -\> R")

    # Inline code containing `[` before a link must stay intact.
    inline_code = heading(
        "#### `&[Self::`[`Item`](https://doc.example/i)`; `[`N`](https://doc.example/n)`]`"
    )
    assert inline_code == (4, "`&[Self::``Item``; ``N``]`")

    # A link label containing escaped brackets unwraps cleanly.
    escaped_label = heading(r"### [Fix array \[closed\]](https://forum.example/q/1)")
    assert escaped_label == (3, r"Fix array \[closed\]")
