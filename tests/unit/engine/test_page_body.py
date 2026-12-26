"""A table, a status board and two kinds of modal on small invented pages."""

from datetime import UTC, datetime

import pytest

from hearth.engine.direct.client import RawResource
from hearth.engine.http_first.extract import read_plain
from hearth.models import Document, ScrapeOptions
from hearth.output.document import render_document, render_header


def read(body: str, *, full: bool = False, title: str = "") -> Document:
    url = "https://example.org/board"
    raw = RawResource(
        url,
        url,
        200,
        {},
        f"<html><head><title>{title}</title></head><body>{body}</body></html>".encode(),
        datetime.now(UTC),
    )
    return read_plain(raw, ScrapeOptions(mode="full" if full else "main"))


def test_dominant_table_inside_complementary_landmark_keeps_its_rows() -> None:
    rows = "".join(
        f"<tr><td>Channel {i}</td><td>Revision {i}.2</td><td><a href='/r{i}'>Get</a></td></tr>"
        for i in range(3)
    )
    doc = read(f"<aside><article><table>{rows}</table></article></aside><p>Help</p>")
    assert "| Channel 2 | Revision 2.2 |" in doc.markdown


@pytest.mark.parametrize(
    "rows",
    [
        "<tr><td><a href='/a'>First index</a></td><td><a href='/b'>Second index</a></td></tr>" * 3,
        "<tr><td><section>North</section></td><td><article>Story and links</article></td></tr>" * 3,
        "<tr><td colspan='2'>Decorative panel with notes and links</td></tr>" * 3,
    ],
)
def test_navigation_and_layout_tables_in_a_sidebar_stay_out(rows: str) -> None:
    doc = read(f"<aside><table>{rows}</table></aside><main><p>Opening hours</p></main>")
    assert doc.markdown == "Opening hours"


def test_status_board_keeps_components_and_incident_with_a_query() -> None:
    doc = read(
        "<main><h2>Service status</h2><div>Dispatch <span>Operational</span></div>"
        "<div>Invoices <span>Degraded</span></div><h2>Open incidents</h2>"
        "<p>Investigating delayed invoices.</p></main><footer>Powered by Example</footer>"
    )
    for query in (None, "current incidents status"):
        reply = render_document(doc, query=query)
        assert all(s in reply for s in ("Dispatch", "Operational", "Degraded", "delayed invoices"))


DIALOG = (
    "<div role='alertdialog' aria-modal='true'><h1>Choose how to read</h1>"
    "<p>Allow cookies and personalised tracking for advertising.</p>"
    "<button>Accept all cookies</button><button>Reject</button></div>"
)


@pytest.mark.parametrize("full", [False, True])
def test_cookie_modal_does_not_replace_short_real_content(full: bool) -> None:
    doc = read(DIALOG + "<main><h1>Final</h1><p>Amber 3, Azure 1.</p></main>", full=full)
    assert doc.ok and "Amber 3, Azure 1." in doc.markdown
    assert "Choose how to read" not in doc.markdown


def test_cookie_modal_over_only_site_navigation_reports_the_consent_wall() -> None:
    doc = read(DIALOG + "<nav><a href='/'>Home</a></nav><footer>Copyright</footer>")
    assert doc.status == "consent_wall" and doc.block and doc.block.kind == "consent_required"
    assert "Content is withheld pending consent" in render_header(doc) and not doc.markdown


def test_non_consent_alert_stays_readable() -> None:
    doc = read("<div role='alertdialog'><h2>Flood alert</h2><p>River road closed.</p></div>")
    assert doc.ok and "River road closed." in doc.markdown


@pytest.mark.parametrize(
    "prompt",
    [
        "Verify you are human",
        "Verifica que eres humano",
        "Bestätigen Sie, dass Sie ein Mensch sind",
        "人間であることを確認してください",
        "Vérifiez que vous êtes humain",
        "Verifique se você é humano",
        "Подтвердите, что вы человек",
        "Verifica di essere umano",
        "Bevestig dat je een mens bent",
        "Potwierdź, że jesteś człowiekiem",
        "请完成拼图验证",
    ],
)
def test_verification_widget_with_local_prompt_and_menu_is_a_block(prompt: str) -> None:
    doc = read(
        f"<section><h1>{prompt}</h1><div role='slider'>↔</div>"
        "<span role='timer'>60</span></section>"
        "<nav><a href='/a'>Directory</a></nav>"
    )
    assert doc.status == "blocked" and doc.block and doc.block.kind == "verification_widget"
    assert not doc.markdown


def test_worked_example_of_a_timed_puzzle_is_still_an_article() -> None:
    doc = read(
        "<article><h1>Making puzzles accessible</h1><p>Keyboard users can operate this "
        "example without a mouse.</p><h2>请完成拼图验证</h2><div role='slider'>Slide</div>"
        "<span role='timer'>60</span></article>"
    )
    assert doc.ok and "Keyboard users" in doc.markdown


def test_linked_row_names_in_a_table_with_column_headings() -> None:
    rows = "<tr><th>Region</th><th>Temperature</th></tr>" + "".join(
        f"<tr><td><a href='/{value}'>{area}</a></td><td>{value}°C</td></tr>"
        for area, value in [("North", 12), ("South", 15)]
    )
    assert "| [South]" in read(f"<aside><table>{rows}</table></aside>").markdown


def test_cookie_choice_over_unmarked_link_bar_or_complete_status_headline() -> None:
    assert (
        read(DIALOG + "<div><a href='/t'>Terms</a> | <a href='/p'>Privacy</a></div>").status
        == "consent_wall"
    )
    assert read(DIALOG + "<main><h1>All systems operational</h1></main>").ok


def test_article_tag_can_wrap_just_a_challenge() -> None:
    doc = read(
        "<article><p>Verifique se você é humano</p><input type='range'>"
        "<span role='timer'>60</span></article>"
    )
    assert doc.status == "blocked"


@pytest.mark.parametrize(
    "body",
    [
        "<main><h1>Verify you are human: why sites ask</h1>"
        "<p>Checks usually finish in 5 seconds.</p></main>",
        "<main class='puzzle'><h1>Word game</h1><div draggable='true'>Z</div>"
        "<span role='timer'>60 seconds</span></main>",
    ],
)
def test_article_about_a_check_and_timed_games_are_content(body: str) -> None:
    assert read(body).ok


@pytest.mark.parametrize(
    "body",
    [
        "<div><h1>Testing accessible forms</h1><p>Move the slider below using the arrow keys.</p>"
        "<form><h2>请完成拼图验证</h2><input type='range'>"
        "<span role='timer'>60</span></form></div>",
        "<article><h1>Verify you are human</h1><p>This phrase appears on many websites when they "
        "want visitors to identify themselves. The next paragraph quotes a typical duration.</p>"
        "<p>60 seconds</p></article>",
    ],
)
def test_prose_around_a_verification_example_survives(body: str) -> None:
    assert read(body).ok


def test_cookie_recall_alert_is_readable() -> None:
    doc = read(
        "<div role='alertdialog'><h1>Food safety recall</h1><p>Our almond cookies may "
        "contain nuts.</p><button>Accept delivery updates</button></div>"
    )
    assert doc.ok and "almond cookies" in doc.markdown


@pytest.mark.parametrize(
    "shell",
    [
        "<main><a href='/terms'>Terms</a><a href='/policy'>Privacy</a></main>",
        "<main>Loading…</main>",
    ],
)
def test_consent_dialog_over_a_shell_remains_a_wall(shell: str) -> None:
    assert read(DIALOG + shell).status == "consent_wall"


def test_widget_with_unknown_prompt_needs_verification_specific_markup() -> None:
    body = (
        "<section class='human-verification'><h1>방문자 확인</h1>"
        "<div draggable='true'>↔</div><span role='timer'>60</span></section>"
    )
    assert read(body).status == "blocked"
    assert read(body.replace("human-verification", "game")).ok


def test_linked_incident_title_is_content_behind_a_consent_dialog() -> None:
    doc = read(DIALOG + "<main><a href='/i'><h2>Water service interrupted</h2></a></main>")
    assert doc.ok and "Water service interrupted" in doc.markdown


@pytest.mark.parametrize(
    ("title", "body"),
    [
        ("Captcha Interception", "<div>© 1999-2026 Example. All rights reserved.</div>"),
        (
            "Captcha Interception",
            "<div>Sorry, we have detected unusual traffic from your network.</div>"
            "<a href='/feedback'>Click to feedback &gt;</a>"
            "<div>© 1999-2026 Example. All rights reserved.</div>",
        ),
        ("", "<div>Sorry, we have detected unusual traffic from your network.</div>"),
        (
            "",
            "<p>Please drag the slider to verify</p><p>Verify to ensure normal access</p>"
            "<a href='/feedback'>Feedback</a><footer>© Example</footer>",
        ),
        (
            "",
            "<h1>Captcha verification</h1><div>Please drag the slider to verify"
            "<input type='range'><span role='timer'>60</span></div>",
        ),
        ("", "<div>请拖动滑块完成验证</div>"),
        ("", "<p>Faites glisser le curseur pour vérifier</p>"),
        ("", "<p>Complete the <strong>puzzle</strong> to verify you are human.</p>"),
    ],
)
def test_verification_screen_needs_no_exposed_control(title: str, body: str) -> None:
    doc = read(body, title=title)
    assert doc.status == "blocked" and doc.block and doc.block.kind == "verification_widget"
    assert doc.markdown == ""


@pytest.mark.parametrize(
    "body",
    [
        "<article><h1>Captcha Interception</h1><p>How to recognise a puzzle check.</p></article>",
        "<h2>Drag the slider to verify</h2><div>$32.50</div><input type=range>",
        "<main><div>Tram 2 is delayed.</div></main><aside>Please drag the slider to verify</aside>",
        "<main><div>Tram 2 is delayed.</div></main><aside>Drag the slider to verify"
        "<input type='range'><span role='timer'>60</span></aside>",
        "<main><p>Please drag the slider to verify is an example of an instruction.</p></main>",
        "<h2>Drag the slider to verify</h2><table><tr><td>Cost</td><td>$3</td></tr></table>",
        "<main><p>Sorry, we have detected unusual traffic from your network.</p>"
        "<p>Order 4417 ships on Tuesday.</p></main>",
        "<main><p>Sites that say we have detected unusual traffic from your network "
        "usually ask for a puzzle next.</p></main>",
    ],
)
def test_check_label_with_independent_content_stays_readable(body: str) -> None:
    assert read(body, title="Captcha Interception").ok


@pytest.mark.parametrize(
    "behind",
    [
        "<main><h1>Spring notes</h1><p>"
        + "The orchard opens at nine and closes at five. " * 30
        + "</p></main>",
        "<main><h1>Spring notes</h1><p>The orchard opens soon.</p></main>",
    ],
    ids=["full-text", "teaser"],
)
def test_text_behind_a_consent_window_is_returned(behind: str) -> None:
    doc = read(behind + DIALOG)
    assert doc.ok and "The orchard opens" in doc.markdown
    assert "Choose how to read" not in doc.markdown


def test_a_consent_window_with_nothing_behind_it_stays_a_wall() -> None:
    doc = read("<header><h1>Orchard</h1></header><div id='app'></div>" + DIALOG)
    assert doc.status == "consent_wall"


FERRY = "<h1>Ferry times</h1><p>The harbour ferry leaves the north pier every forty minutes.</p>"
SHOWS = "document.getElementsByTagName('body')[0].style.display='';"


def hidden_body(script: str) -> Document:
    url = "https://example.org/ferry"
    page = f'<html><body style="color: red; display:none"><script>{script}</script>{FERRY}'
    raw = RawResource(url, url, 200, {}, page.encode(), datetime.now(UTC))
    return read_plain(raw, ScrapeOptions())


@pytest.mark.parametrize("test", ["self==top", "window.top === window.self", "top == self"])
def test_a_page_hidden_until_it_is_not_in_a_frame_is_read(test: str) -> None:
    doc = hidden_body(f"if({test}){{{SHOWS}}}else{{top.location=self.location;}}")
    assert doc.status == "ok" and "every forty minutes" in doc.markdown


@pytest.mark.parametrize("script", ["", f"if(paid){{{SHOWS}}}", "if(self==top){track();}"])
def test_a_page_hidden_for_another_reason_is_not_read(script: str) -> None:
    assert "every forty minutes" not in hidden_body(script).markdown
