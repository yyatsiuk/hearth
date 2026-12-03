"""Only mark links at the edges of prose blocks are publishing controls."""

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from hearth.engine.adapters.common import html_markdown
from hearth.engine.direct.client import RawResource
from hearth.engine.http_first.extract import read_plain
from hearth.models import ScrapeOptions

URL = "https://example.org/guide"


def _snapshot_markdown(html: str, url: str) -> str:
    raw = RawResource(url, url, 200, {}, html.encode(), datetime.now(UTC))
    return read_plain(raw, ScrapeOptions()).markdown


@pytest.mark.parametrize("read", [_snapshot_markdown, html_markdown])
def test_edge_marks_in_paragraphs_lists_tables_and_definitions(
    read: Callable[[str, str], str],
) -> None:
    html = """<main><p id="one">First paragraph.<a class="pilcrow" href="#one">¶</a></p>
        <p> <a id="two"></a><span><a class="headerlink" href="/guide#two">§<wbr></a></span>
        Next paragraph.</p>
        <ul><li id="item">Use <b>care<span><a href="#item">#</a></span></b> </li></ul>
        <table><tr><th id="key"><a href="#key">🔗</a>Key</th></tr>
        <tr><td id="unit">Litre<a href="#unit"><em>¶</em></a></td></tr></table>
        <dl><dt id="name">Term<a href="#name">¶</a></dt>
        <dd id="def"><a href="https://example.org:443/guide#def">¶</a>Definition</dd></dl>
        </main>"""
    clean = read(html, URL)
    assert "First paragraph." in clean and "Next paragraph." in clean
    assert "- Use **care**" in clean.splitlines()
    assert "Key" in clean and "Litre" in clean
    assert "Term" in clean and "Definition" in clean
    assert all(mark not in clean for mark in ("¶", "§", "🔗", "#item"))


@pytest.mark.parametrize("read", [_snapshot_markdown, html_markdown])
def test_prose_marks_and_links_with_other_meanings_survive(
    read: Callable[[str, str], str],
) -> None:
    html = """<main><p>§ 230 uses a section sign. A ¶ denotes a paragraph. Literal ¶</p>
        <p>Another page<a href="other#part">¶</a></p>
        <p>See <span><a href="#part">§</a></span> within this sentence.</p>
        <p>Read <a href="#part">§ 230</a></p>
        <p><a role="doc-backlink" href="#note">¶</a></p>
        <p>Whole page<a href="/guide">¶</a></p>
        <p>Other port<a href="https://example.org:8443/guide#part">¶</a></p></main>"""
    md = read(html, URL)
    assert "§ 230 uses a section sign. A ¶ denotes a paragraph. Literal ¶" in md
    assert "Another page[¶](https://example.org/other#part)" in md
    assert "See [§](https://example.org/guide#part) within this sentence." in md
    assert "Read [§ 230](https://example.org/guide#part)" in md
    assert "[¶](https://example.org/guide#note)" in md
    assert "Whole page[¶](https://example.org/guide)" in md
    assert "Other port[¶](https://example.org:8443/guide#part)" in md


@pytest.mark.parametrize("read", [_snapshot_markdown, html_markdown])
def test_examples_drop_the_sibling_permalink_and_keep_the_listing(
    read: Callable[[str, str], str],
) -> None:
    html = """<main><div id="source"><pre>print("¶")</pre>
        <a class="pilcrow" href="#source">¶</a></div>
        <ul><li>Diagram<div id="figure" class="artwork"><pre>A -&gt; B</pre>
        <a class="pilcrow" href="#figure">¶</a></div></li></ul>
        <div id="other"><pre>Other example</pre><a href="elsewhere#source">§</a></div>
        <div id="notes"><pre>Notes</pre><a href="#figure">§</a></div></main>"""
    md = read(html, URL)
    assert 'print("¶")' in md and "A -> B" in md
    assert "[¶]" not in md
    assert "[§](https://example.org/elsewhere#source)" in md
    assert "[§](https://example.org/guide#figure)" in md


@pytest.mark.parametrize("read", [_snapshot_markdown, html_markdown])
def test_empty_fragment_mark_is_removed_but_a_whole_page_link_is_kept(
    read: Callable[[str, str], str],
) -> None:
    html = '<p>Done.<a href="#">¶</a></p><p>Next.<a href="/guide#">¶</a></p>'
    assert read(html + '<p>Whole<a href="/guide">¶</a></p>', URL).splitlines() == [
        "Done.",
        "",
        "Next.",
        "",
        "Whole[¶](https://example.org/guide)",
    ]


@pytest.mark.parametrize("read", [_snapshot_markdown, html_markdown])
def test_edit_action_recognizes_the_pages_default_port(read: Callable[[str, str], str]) -> None:
    html = """<main><h2>Verbs</h2><a href="/w/index.php?action=edit&amp;section=1">edit</a>
        <h3>Examples</h3><a href="https://example.org:8443/w/index.php?action=edit&amp;section=1">
        Other editor</a></main>"""
    md = read(html, "https://example.org:443/guide")
    assert "## Verbs" in md and "[edit]" not in md
    assert "[Other editor](https://example.org:8443/" in md
