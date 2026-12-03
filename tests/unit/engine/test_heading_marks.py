"""Heading chrome must disappear without consuming another destination or a body anchor."""

from datetime import UTC, datetime

from hearth.engine.adapters.common import html_markdown
from hearth.engine.direct.client import RawResource
from hearth.engine.http_first.extract import read_plain
from hearth.models import ScrapeOptions

URL = "https://example.org/manual"


def _read(html: str) -> str:
    raw = RawResource(URL, URL, 200, {}, html.encode(), datetime.now(UTC))
    return read_plain(raw, ScrapeOptions()).markdown


def test_own_heading_links_keep_the_title_and_other_destinations() -> None:
    md = _read("""
        <main><section id="parts"><h2><a href="#parts"><em>Parts</em></a>
        <a href="#parts">¶</a><a href="#parts"><img alt="Link icon" src="/icon"></a></h2>
        <h3 id="map"><a href="#index">Map</a><a href="#map">§</a></h3>
        <h3><a href="/other#map">Other map</a> ¶</h3>
        <h3>C#</h3>
        <dl><dt class="sig" id="build">tool.build()<a href="#build" class="headerlink">¶</a></dt>
        <dd>Build the parts.</dd></dl></section></main>""")
    assert md.splitlines()[0] == "## *Parts*"
    assert "### [Map](https://example.org/manual#index)" in md
    assert "### [Other map](https://example.org/other#map)" in md
    assert "### C#" in md and "tool.build()" in md
    assert "¶" not in md and "§" not in md


def test_links_adjacent_to_a_heading_leave_body_links_and_footnotes_alone() -> None:
    md = _read("""
        <h2 id="tools">Tools</h2> <a href="#tools">Permalink</a>
        <h3 id="files">Files</h3><a href="/manual">🔗</a>
        <p>See <a href="#tools">tools</a>. The paragraph ends with ¶</p>
        <p><a href="#fnref" role="doc-backlink">↩</a></p>
        <ul><li><a href="#files">Files</a></li></ul>""")
    assert "## Tools" in md and "### Files" in md and "Permalink" not in md and "🔗" not in md
    assert "See [tools](https://example.org/manual#tools). The paragraph ends with ¶" in md
    assert "[↩](https://example.org/manual#fnref)" in md
    assert "- [Files](https://example.org/manual#files)" in md


def test_wiki_edit_controls_use_markup_and_query_fields() -> None:
    md = _read("""
        <h1>Verbs<span class="mw-editsection">[<a href="/edit">Wijzigen</a>]</span></h1>
        <h2>Reading</h2><span class="other mw-editsection"><a href="/e">修改</a></span>
        <h2>Writing<a href="/w/index.php?section=3&amp;action=edit">Sunting</a></h2>
        <h3>Notes</h3><a href="/w/index.php?action=edit&amp;section=4">Ubah</a>
        <p>See <a href="/help?action=editor">the editor</a> and
        <a href="/example?action=edit">the example action</a>.</p>""")
    assert [line for line in md.splitlines() if line.startswith("#")] == [
        "# Verbs",
        "## Reading",
        "## Writing",
        "### Notes",
    ]
    assert all(label not in md for label in ("Wijzigen", "修改", "Sunting", "Ubah"))
    assert "[the editor]" in md and "[the example action]" in md


def test_numbered_heading_preserves_inline_spaces_and_normal_list_escaping() -> None:
    md = _read("""
        <section id="s1"><h2 id="name"><a href="#s1">1. </a><a href="#name">Making parts</a></h2>
        <h3><a href="/else">9.2. </a><em>Another</em> part</h3>
        <h4>1. <b>Done</b></h4><p>1. Plain paragraph</p>
        <ol><li>1. First item</li></ol></section>""")
    assert "## 1. Making parts" in md
    assert "### [9.2.](https://example.org/else) *Another* part" in md
    assert "#### 1. **Done**" in md
    assert r"1\. Plain paragraph" in md and r"1. 1\. First item" in md


def test_heading_links_keep_their_title_and_distinct_destinations() -> None:
    md = _read("""
        <section id="intro"><h2><a class="headerlink" href="#intro">Introduction</a></h2>
        <h3 id="details">About <a href="#intro">the introduction</a></h3>
        <h3><a href="/editor?action=edit">Editor</a> <a role="doc-noteref" href="#n1">§</a></h3>
        <h3>Key <code>#</code></h3><h3>Learn C<span>#</span></h3>
        <h3>Examples<span> #</span></h3><h3>Symbols<em>¶</em></h3></section>""")
    assert "## Introduction" in md
    assert "### About [the introduction](https://example.org/manual#intro)" in md
    assert (
        "### [Editor](https://example.org/editor?action=edit) [§](https://example.org/manual#n1)"
        in md
    )
    assert r"### Learn C\#" in md.splitlines()
    assert "### Key `#`" in md
    assert "### Examples" in md.splitlines() and "### Symbols" in md.splitlines()


def test_an_adjacent_link_may_be_the_start_of_a_sentence() -> None:
    md = _read("""
        <h2 id="help">Help</h2><a href="/manual">The manual</a> describes the project.
        <h3 id="build">Building</h3><span><a href="#build">Share link</a></span>
        <p>Instructions.</p>""")
    assert "[The manual](https://example.org/manual) describes the project." in md
    assert "Share link" not in md


def test_fragment_reader_keeps_external_links_and_removes_standalone_wiki_actions() -> None:
    html = """<h2 id="part"><a href="#part">Part</a></h2>
        <p><a href="?action=edit">Wijzigen</a></p>
        <h3><a href="https://elsewhere.example/index.php?action=edit">Remote editor</a></h3>
        <p><a href="#part">Part</a></p>"""
    md = html_markdown(html, URL)
    assert "## Part" in md and "Wijzigen" not in md
    assert "### [Remote editor](https://elsewhere.example/index.php?action=edit)" in md
    assert md.endswith("[Part](https://example.org/manual#part)")
