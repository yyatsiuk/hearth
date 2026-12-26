from datetime import UTC, datetime

import pytest

from hearth.engine.direct.client import RawResource
from hearth.engine.document.assemble import from_snapshot
from hearth.engine.http_first.extract import layout_free_snapshot
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect
from hearth.models import Document, Mode, ScrapeOptions


def read(html: str, mode: Mode = "main") -> Document:
    url = "https://example.org/report"
    snapshot = layout_free_snapshot(
        RawResource(url, url, 200, {}, html.encode(), datetime.now(UTC))
    )
    return from_snapshot(snapshot, ScrapeOptions(mode=mode))


@pytest.mark.parametrize("mode", ["main", "full"])
def test_hidden_answers_follow_their_own_controls_without_furniture(mode: Mode) -> None:
    doc = read(
        """
        <main><h1>Field guide</h1>
        <h2><button aria-expanded="false" aria-controls="soil">Which soil?</button></h2>
        <div hidden id="soil"><p>Use fine sand.<span class="sr-only">Use fine sand.</span></p>
        <div role="dialog">Panel preferences</div><template>Stub content</template>
        <nav><a href="/index">Related destinations</a></nav></div>
        <a role="button" aria-expanded="false" aria-controls="depth" href="#depth"
           data-toggle="collapse">Depth</a>
        <section id="depth" style="display:none"><p>Dig two metres.</p></section>
        <h2><button aria-expanded="false" aria-controls="opts" aria-haspopup="menu">
          Options</button></h2>
        <div id="opts" role="menu" hidden><p>Account options</p></div>
        <dialog><h3><button aria-expanded="false" aria-controls="empty">
          Settings</button></h3></dialog>
        </main>""",
        mode,
    )
    text = doc.markdown
    assert text.index("Which soil?") < text.index("Use fine sand.") < text.index("Depth")
    assert text.index("Depth") < text.index("Dig two metres.")
    assert text.count("Use fine sand.") == 1
    assert all(
        word not in text
        for word in ("Stub content", "destinations", "preferences", "Account options")
    )
    assert not any("collapsed" in w for w in doc.diagnostics.warnings)


def test_parallel_tab_bodies_keep_their_headings_and_skip_the_duplicate_selector() -> None:
    doc = read("""
        <main><h1>Field methods</h1><div class="reading-tabs">
        <ul><li><a href="#one">Totals</a></li><li><a href="#two">Notes</a></li></ul>
        <div class="tab-page" id="one"><h2 hidden>Totals</h2><p>Twenty samples.</p></div>
        <div class="tab-page" id="two" hidden><h2>Notes</h2><p>Sampled weekly.</p></div>
        </div></main>""")
    assert doc.markdown.count("Totals") == doc.markdown.count("Notes") == 1
    assert "## Totals\n\nTwenty samples." in doc.markdown
    assert "## Notes\n\nSampled weekly." in doc.markdown


def test_missing_panels_report_the_count_once_excluding_controls_and_loaded_answers() -> None:
    doc = read("""
        <main><h1>Methods</h1>
        <h2><button aria-expanded="false" aria-controls="one">First answer</button></h2>
        <div id="one" hidden><template>Available later</template></div>
        <h2><button aria-expanded="false" aria-controls="two">Another answer</button></h2>
        <h2><button aria-expanded="false" aria-controls="three">Third answer</button></h2>
        <div id="three" hidden><p>Ready now.</p></div>
        <button aria-expanded="false" aria-controls="menu">Share</button>
        </main>""")
    messages = [w for w in doc.diagnostics.warnings if "collapsed" in w]
    assert len(messages) == 1 and "2 collapsed sections" in messages[0]
    assert "First answer" in messages[0] and "Another answer" in messages[0]
    assert "Ready now." in doc.markdown


def test_tablike_classes_without_independent_headed_bodies_do_not_reveal_menus() -> None:
    doc = read(
        """
        <main><h1>A report</h1><p>Public material.</p>
        <nav><div class="tabs"><div class="tab" hidden><h2>Help</h2><p>Hidden link.</p></div>
        <div class="tab" hidden><h2>Tools</h2><p>Hidden tools.</p></div></div></nav>
        <div class="tab-set"><div hidden class="tab">Hidden menu item</div>
        <div hidden class="tab">Another hidden menu item</div></div></main>""",
        "full",
    )
    assert "Hidden" not in doc.markdown


def test_empty_native_disclosures_and_named_tabs_but_not_illustrations_are_reported() -> None:
    doc = read("""
        <main><h1>Handbook</h1><details><summary>Notes</summary></details>
        <div role="tabpanel" hidden aria-label="Data"><h2>Data</h2></div>
        <details><summary>Diagram</summary><img src="/a.png" alt="A figure"></details>
        <div role="tabpanel" hidden aria-label="Gallery"><img src="/b.png"></div>
        <div class="private-content"><div class="report-tabs">
          <div class="tab" hidden><h2>Trial</h2><p>Private manuscript.</p></div>
          <div class="tab" hidden><h2>Work</h2><p>Private methods.</p></div>
        </div></div></main>""")
    (message,) = (w for w in doc.diagnostics.warnings if "collapsed" in w)
    assert "2 collapsed sections" in message and "Notes" in message and "Data" in message
    assert "Gallery" not in message and "Diagram" not in message
    assert "Private manuscript" not in doc.markdown


def test_existing_tab_text_keeps_its_own_caption_and_selection_controls() -> None:
    doc = read("""
        <main><h1>Budget tiers</h1><div role="tablist">
        <button role="tab" aria-selected="false" aria-controls="preview">Preview</button>
        </div><div role="tabpanel" id="preview" hidden><div><p>Preview</p>
        <input type="checkbox" checked>Apply discount</div></div></main>""")
    assert doc.markdown.count("Preview") == 1
    assert "[x]" in doc.markdown


def test_linkonly_navigation_is_left_closed_and_file_links_are_retained() -> None:
    doc = read(
        """
        <main><h1>Published report</h1>
        <h2><a role="button" data-toggle="collapse" aria-controls="places" aria-expanded="false"
        href="#places">Places</a></h2><section hidden id="places">
        <a href="/home">Landing page</a><a href="/events">Event calendar</a></section>
        <h2><button aria-expanded="false" aria-controls="docs">Downloads</button></h2>
        <div id="docs" hidden><a href="/study.pdf">Study design</a>
          <a href="/data.csv">Results</a></div></main>""",
        "full",
    )
    assert "Landing page" not in doc.markdown and "Event calendar" not in doc.markdown
    assert "[Study design]" in doc.markdown and "[Results]" in doc.markdown


@pytest.mark.parametrize("mode", ["main", "full"])
def test_bound_aria_panel_drops_its_unrelated_hidden_widgets_and_duplicate_labels(
    mode: Mode,
) -> None:
    doc = read(
        """
        <main><h2><button aria-expanded="false" aria-controls="soil">Soil</button></h2>
        <div role="tabpanel" id="soil" hidden><p>Use sand.<i class="sr-only">Use sand.</i></p>
        <div hidden><p>Mobile duplicate.</p></div><nav>Submenu links</nav>
        <div role="dialog">Account dialog</div></div>
        <h2><button aria-expanded="false" aria-controls="salt">Salt</button></h2>
        <div id="salt" hidden><nav>Actions</nav><div hidden>Widget template</div></div></main>""",
        mode,
    )
    assert doc.markdown.count("Use sand.") == 1
    assert all(x not in doc.markdown for x in ("Mobile duplicate", "Submenu", "Account dialog"))
    assert any("Salt" in warning and "collapsed" in warning for warning in doc.diagnostics.warnings)


def test_separate_controls_name_their_own_bodies_once_in_body_order() -> None:
    doc = read("""
        <main><h1>Conditions</h1><h2><button aria-expanded="false" aria-controls="a">
        Coast</button></h2><h2><button aria-expanded="false" aria-controls="b">Valley</button></h2>
        <div id="a" hidden><p>Windy afternoon.</p></div>
        <div id="b" hidden><p>Still morning.</p></div></main>""")
    assert "## Coast\n\nWindy afternoon.\n\n## Valley\n\nStill morning." in doc.markdown
    assert doc.markdown.count("Coast") == doc.markdown.count("Valley") == 1


def test_gallery_tabs_and_checkbox_settings_do_not_gain_panel_headings() -> None:
    doc = read("""
        <h1>Guide</h1><div role="tablist">
        <button role="tab" aria-selected="false" aria-controls="slide"
          aria-label="Slide 2"></button>
        <button role="tab" aria-selected="false" aria-controls="prefs">Graph</button></div>
        <div role="tabpanel" id="slide" hidden><img alt="View from above" src="/a.png"></div>
        <div role="tabpanel" id="prefs" hidden>
        <label><input type="checkbox">Display costs</label>
        <label><input type="checkbox">Display totals</label></div>""")
    assert "Slide 2" not in doc.markdown and "### Graph" not in doc.markdown
    assert doc.markdown.count("[ ]") == 2
    assert not any("collapsed" in warning for warning in doc.diagnostics.warnings)


def test_a_control_with_a_layout_box_but_hidden_by_css_cannot_disclose_a_body() -> None:
    doc = read("""
        <main><h1>Visible report</h1><h2><button style="visibility:hidden"
        aria-controls="extra" aria-expanded="false">Invisible button</button></h2>
        <div id="extra" hidden><p>Hidden auxiliary prose.</p></div></main>""")
    assert "Hidden auxiliary prose" not in doc.markdown


def test_more_than_three_missing_panels_names_first_three_and_drops_empty_headings() -> None:
    doc = read("""
        <main><h1>Insulated Bottle</h1><p>Double-wall stainless steel bottle.</p>
        <h2><button aria-expanded="false" aria-controls="p1">Lead time</button></h2>
        <div id="p1" hidden></div>
        <h2><button aria-expanded="false" aria-controls="p2">Shipping</button></h2>
        <div id="p2" hidden></div>
        <h2><button aria-expanded="false" aria-controls="p3">Warranty</button></h2>
        <div id="p3" hidden></div>
        <h2><button aria-expanded="false" aria-controls="p4">Compliance</button></h2>
        <div id="p4" hidden></div>
        </main>""")
    (message,) = (w for w in doc.diagnostics.warnings if "collapsed" in w)
    assert "4 collapsed sections had no text in the captured page" in message
    assert "“Lead time”, “Shipping”, “Warranty”, and 1 more" in message
    for heading in ("Lead time", "Shipping", "Warranty", "Compliance"):
        assert heading not in doc.markdown


def test_headed_accordions_without_aria_controls_report_missing_but_keep_loaded_siblings() -> None:
    doc = read("""
        <main><h1>Handheld Console</h1><p>Portable console with detachable controllers.</p>
        <section><button aria-expanded="false"><h2>Specs</h2></button></section>
        <section><button aria-expanded="false"><h2>Warranty</h2></button></section>
        <section>
          <div class="hdr"><button aria-expanded="false"><h2>Overview</h2></button></div>
          <div class="body"><p>Includes dock and HDMI cable.</p></div>
        </section></main>""")
    (message,) = (w for w in doc.diagnostics.warnings if "collapsed" in w)
    assert "2 collapsed sections" in message
    assert "“Specs”" in message and "“Warranty”" in message
    assert "Overview" not in message
    assert "## Specs" not in doc.markdown and "## Warranty" not in doc.markdown
    assert "## Overview" in doc.markdown and "Includes dock and HDMI cable." in doc.markdown


def test_missing_panel_falls_back_to_title_or_image_alt_for_its_name() -> None:
    doc = read("""
        <main><h1>Pump</h1><p>Electric pump specs.</p>
        <h2><button aria-expanded="false" aria-controls="a" title="Packaging"></button></h2>
        <div id="a" hidden></div>
        <h2><button aria-expanded="false" aria-controls="b">
          <img alt="Dimensions" src="/d.png"></button></h2>
        <div id="b" hidden></div></main>""")
    (message,) = (w for w in doc.diagnostics.warnings if "collapsed" in w)
    assert "“Packaging”" in message and "“Dimensions”" in message


def test_empty_target_preserves_heading_for_body_in_following_sibling() -> None:
    doc = read("""
        <main><h1>Reeds</h1>
        <section><div><h2><button aria-expanded="false"
          aria-controls="drawer">Sizes</button></h2></div>
          <div id="drawer" hidden></div>
          <section><h3>Small</h3><p>For stems below 4 mm.</p></section>
        </section></main>""")
    assert "## Sizes\n\n### Small" in doc.markdown


def test_heading_and_button_are_distinct_when_target_is_missing() -> None:
    doc = read("""
        <main><h1>Reeds</h1>
        <h2>Adjustments <button aria-controls="footnotes"
          aria-expanded="false">Footnotes</button></h2>
        <div>Loosen the bracket before raising the reed.</div></main>""")
    assert "## Adjustments" in doc.markdown
    assert any("Footnotes" in w for w in doc.diagnostics.warnings)


@pytest.mark.parametrize("wrapped", [False, True])
def test_explicit_hidden_option_group_supplies_its_buttons_inert_names(wrapped: bool) -> None:
    choices = '<button aria-label="Blue"></button><button aria-label="Red"></button>'
    target = (
        f'<div hidden id="colors"><div role="radiogroup" aria-label="Color">{choices}</div></div>'
        if wrapped
        else f'<div hidden id="colors" role="radiogroup">{choices}</div>'
    )
    doc = read(f"""
        <main><h1>Fabric</h1>
        <h2><button aria-controls="colors" aria-expanded="false">Color</button></h2>
        {target}<h2>Shipping</h2><p>One crate.</p></main>""")
    assert "Color: Blue, Red" in doc.markdown
    assert not any("collapsed" in warning for warning in doc.diagnostics.warnings)


@pytest.mark.parametrize(
    ("heading", "body", "missing"),
    [
        ("Product reviews (0)", "", False),
        (
            "Verified customer reviews for the revised illustrated edition of this handbook (0)",
            "",
            False,
        ),
        ("Reader comments (0) for this edition", "", False),
        ("0 customer reviews", "", False),
        ("Reviews (12) and comments (0)", "", True),
        ("Comments (12)", "", True),
        ("Comments (0)", "Comments are closed.", False),
        ("Chapter 10", "", True),
    ],
)
def test_empty_panel_respects_its_stated_count(heading: str, body: str, missing: bool) -> None:
    doc = read(f"""
        <main><h1>Field notes</h1><p>A report from the April survey.</p>
        <h2><button aria-expanded="false" aria-controls="notes">{heading}</button></h2>
        <div id="notes" hidden><p>{body}</p></div></main>""")
    assert doc.ok
    warnings = [w for w in doc.diagnostics.warnings if w.startswith("incomplete:")]
    assert warnings == (
        [f"incomplete: 1 collapsed section had no text in the captured page (“{heading}”)."]
        if missing
        else []
    )
    if body:
        assert heading in doc.markdown and body in doc.markdown


def test_collapsed_section_count_can_be_beside_its_button() -> None:
    doc = read("""
        <main><h1>Field notes</h1><p>A report from the April survey.</p>
        <h2><button aria-expanded="false" aria-controls="a">Reader notes</button> (0)</h2>
        <div id="a" hidden></div>
        <h2><button aria-expanded="false" aria-controls="b">Errata</button> (12)</h2>
        <div id="b" hidden></div></main>""")
    assert [w for w in doc.diagnostics.warnings if w.startswith("incomplete:")] == [
        "incomplete: 1 collapsed section had no text in the captured page (“Errata (12)”)."
    ]


def test_adjacent_control_labels_are_separate_without_splitting_inline_words() -> None:
    doc = read(
        '<main><h1>Deck guide</h1><div><label for="left">Fore<span>deck</span></label>'
        '<label for="right">Afterdeck</label></div><p>Fore<span>castle</span>.</p></main>'
    )
    assert "Foredeck Afterdeck" in doc.markdown
    assert "Forecastle." in doc.markdown


def _folded(answer: Node, *, height: float = 0, name: str = "Which soil?") -> str:
    """A question that opens the box after it without naming it, as cloud.google.com's do."""
    line = Rect(300, 300, 700, 40)

    def text(tag: str, words: str) -> Node:
        return Node(tag, rect=line, children=(Node("#text", text=words, rect=line),))

    button = Node(
        "div",
        attrs={"role": "button", "aria-expanded": "false"},
        rect=line,
        children=(Node("div", rect=line, children=(text("h4", name),)),),
    )
    panel = Node("div", rect=Rect(300, 340, 700, height), children=(answer,))
    item = Node("div", rect=line, children=(button, panel))
    page = Node(
        "body", rect=line, children=(text("h1", "Field guide"), item, text("p", "The end."))
    )
    snapshot = PageSnapshot(
        url="https://example.org/guide",
        final_url="https://example.org/guide",
        root=page,
        viewport=(1280, 900),
        scroll_size=(1280, 900),
        title="Field guide",
        http_status=200,
        headers={},
    )
    return from_snapshot(snapshot, ScrapeOptions(mode="main")).markdown


def _answer(styles: dict[str, str], *, inherited: bool = False, seen: bool = False) -> Node:
    line = Rect(300, 340, 700, 40)
    words = Node("#text", text="Use fine sand from the quay.", rect=line)
    kept = {k: v for k, v in styles.items() if k == "visibility"} if inherited else {}
    inside = Node("p", rect=line, styles=kept, children=(words,))
    return Node("div", rect=line, styles=styles, was_visible=seen, children=(inside,))


def test_a_folded_answer_is_read_after_a_question_that_does_not_name_it() -> None:
    text = _folded(_answer({"opacity": "0"}))
    assert text.index("Which soil?") < text.index("Use fine sand") < text.index("The end.")


def test_hiding_inherited_from_the_folded_box_does_not_lose_its_answer() -> None:
    veiled = {"opacity": "0", "visibility": "hidden"}
    answer = _answer(veiled, inherited=True)
    assert "Use fine sand" in _folded(Node("div", rect=answer.rect, children=(answer,)))


def test_a_menu_of_links_after_a_folded_heading_stays_out() -> None:
    line = Rect(300, 340, 700, 40)
    link = Node(
        "a",
        attrs={"href": "/harbour"},
        rect=line,
        children=(Node("#text", text="Harbour stones", rect=line),),
    )
    menu = Node("div", rect=line, styles={"opacity": "0"}, children=(link,))
    assert "Harbour stones" not in _folded(menu, name="Explore")


def test_faded_text_in_a_box_with_a_height_is_not_taken_for_a_folded_answer() -> None:
    assert "Use fine sand" not in _folded(_answer({"opacity": "0"}), height=40)
