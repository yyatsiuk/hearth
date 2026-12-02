"""Only mark links at the edges of prose blocks are publishing controls."""

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from hearth.engine.adapters.common import html_markdown
from hearth.engine.direct import RawResource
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
    assert "Use **care**" in clean and "Key" in clean and "Litre" in clean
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
