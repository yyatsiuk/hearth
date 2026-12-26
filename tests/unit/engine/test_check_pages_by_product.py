"""Visitor-check pages are reported as checks, whatever the product, and real pages are not.

Every page here is written for the test: the structure of each check product's page (its
script ids, paths and headers) is what a detector can know, not any recorded copy of a site.
"""

from datetime import UTC, datetime

import pytest

from hearth.engine.detect.checks import passable
from hearth.engine.direct.client import RawResource
from hearth.engine.http_first.extract import read_plain
from hearth.models import Document, ScrapeOptions

URL = "https://example.com/docs/start"
LOREM = (
    "The committee reviewed the inspection report, compared the repair estimates and voted "
    "to reopen the bridge once the second survey is finished. "
)


def read(
    head: str,
    body: str,
    *,
    headers: dict[str, str] | None = None,
    status: int = 200,
) -> Document:
    html = f"<html><head>{head}</head><body>{body}</body></html>"
    raw = RawResource(
        URL,
        URL,
        status,
        {"content-type": "text/html", **(headers or {})},
        html.encode(),
        datetime.now(UTC),
    )
    return read_plain(raw, ScrapeOptions())


def article(sentences: int) -> str:
    return "".join(f"<p>{LOREM}</p>" for _ in range(sentences))


ANUBIS_HEAD = (
    "<title>{title}</title>"
    '<link rel="stylesheet" href="/.within.website/x/xess/xess.min.css">'
    '<meta name="robots" content="noindex,nofollow">'
    '<script id="anubis_version" type="application/json">"1.0.0"</script>'
    '<script id="anubis_challenge" type="application/json">{{"rules":{{}}}}</script>'
    '<script id="anubis_base_prefix" type="application/json">""</script>'
)
ANUBIS_BODY = (
    '<div id="top"><h1 id="title">{title}</h1><p id="status">{status}</p>'
    "<details><summary>Why am I seeing this?</summary><p>The administrator of this site set up "
    "a proof-of-work check against automated traffic. Your browser solves a small calculation "
    "and is then let in. Plugins that block modern scripts will stop it.</p></details>"
    '<script id="anubis-main" type="module" '
    'src="/.within.website/x/cmd/anubis/static/js/main.mjs"></script></div>'
)
ANUBIS_TITLE = "Making sure you're not a bot!"


def anubis(title: str = ANUBIS_TITLE, status: str = "Loading...") -> tuple[str, str]:
    return ANUBIS_HEAD.format(title=title), ANUBIS_BODY.format(title=title, status=status)


CERBERUS_HEAD = (
    "<title>Cerberus Challenge</title>"
    '<link rel="stylesheet" href="/.cerberus/static/assets/global.css">'
)
CERBERUS_BODY = (
    '<h1 id="title">Making sure you\'re not a bot!</h1><div id="main-area">'
    '<p id="status">Performing browser checks...</p><p id="metrics">Difficulty: 12</p>'
    "<details><summary>Why am I seeing this?</summary><p>This site runs a proof-of-work "
    "challenge to verify each request.</p></details></div>"
)
CIRCLE_BODY = (
    '<h1 id="title">Making sure you\'re not a bot!</h1><h2>Click the Circle</h2>'
    "<p>Click on the flickering circle to continue</p>"
    '<canvas id="click-canvas" width="300" height="300"></canvas>'
    '<form id="circle-form" method="GET" action="/.within.website/x/cmd/anubis/api/pass">'
    '<input type="hidden" name="id" value="1"></form>'
    '<script id="anubis_challenge" type="application/json">{}</script>'
)
UNKNOWN_HEAD = '<title>Are you a robot?</title><script src="/static/bot-challenge.js"></script>'
UNKNOWN_BODY = (
    "<h1>Are you a robot?</h1><p>Please wait while we check your browser. This usually takes "
    "a few seconds and the page reloads by itself.</p>"
)


def check_pages() -> dict[str, Document]:
    head, body = anubis()
    custom_head, custom_body = anubis("Checking if you are not a bot", "Calculating...")
    return {
        "anubis": read(head, body),
        "anubis-custom-title": read(custom_head, custom_body),
        "anubis-circle": read(ANUBIS_HEAD.format(title=ANUBIS_TITLE), CIRCLE_BODY),
        "anubis-refresh-gateway": read(
            head,
            body.replace("Loading...", "Please wait a moment while we ensure your security."),
            headers={"refresh": "3; url=/.within.website/x/cmd/anubis/api/pass-challenge?id=1"},
        ),
        "cerberus": read(CERBERUS_HEAD, CERBERUS_BODY, headers={"x-cerberus-status": "CHALLENGE"}),
        "cerberus-without-header": read(CERBERUS_HEAD, CERBERUS_BODY),
        "unknown-product-by-shape": read(UNKNOWN_HEAD, UNKNOWN_BODY),
    }


@pytest.mark.parametrize("name", list(check_pages()))
def test_a_check_page_is_blocked_not_ok(name: str) -> None:
    doc = check_pages()[name]
    assert doc.status == "blocked", doc.markdown
    assert doc.block is not None and doc.block.kind == "waf_generic"
    assert passable(doc) and not doc.markdown


def test_the_evidence_names_the_product() -> None:
    pages = check_pages()
    assert pages["anubis"].block is not None and "Anubis" in pages["anubis"].block.evidence
    assert pages["cerberus"].block is not None and "Cerberus" in pages["cerberus"].block.evidence


def real_pages() -> dict[str, Document]:
    head, _ = anubis()
    return {
        # An article about check pages that quotes the title sentence and the product's name.
        "article-about-bot-checks": read(
            "<title>Why sites say: making sure you're not a bot</title>",
            "<article><h1>Making sure you're not a bot</h1>"
            "<p>Anubis, a proof-of-work check, shows a loading screen while the browser works.</p>"
            + article(30)
            + "</article>",
        ),
        # The exact title sentence on a short page of real prose: nothing waits, nothing loads.
        "short-essay-with-the-title-sentence": read(
            "<title>Making sure you're not a bot!</title>",
            "<main><h1>Making sure you're not a bot!</h1>" + article(3) + "</main>",
        ),
        # The product's script ids stay in the markup of a page that is the real content.
        "product-marker-with-real-content": read(
            head, "<main><h1>Bridge</h1>" + article(40) + "</main>"
        ),
        "product-marker-on-a-short-real-page": read(
            head.replace("Making sure you're not a bot!", "Opening hours"),
            "<main><h1>Opening hours</h1><p>The library is open from nine to five on weekdays "
            "and closed on public holidays. Ask at the desk for help.</p></main>",
        ),
        "check-widget-beside-a-real-form": read(
            "<title>Contact us</title>",
            "<main><h1>Contact us</h1><p>Write to the team and we reply within two days.</p>"
            '<form action="/send"><label>Message <textarea name="m"></textarea></label>'
            '<div class="cf-turnstile" data-sitekey="x"></div>'
            '<iframe src="https://challenges.example.net/turnstile/v0/api.js"></iframe>'
            '<button type="submit">Send</button></form></main>',
        ),
        "status-page-that-refreshes": read(
            "<title>Status</title>",
            "<main><h1>Status</h1><p>All systems operational.</p></main>",
            headers={"refresh": "30"},
        ),
    }


@pytest.mark.parametrize("name", list(real_pages()))
def test_a_real_page_stays_ok(name: str) -> None:
    doc = real_pages()[name]
    assert doc.ok and doc.block is None, doc.block
    assert doc.markdown


SCRIPT_REQUIRED = {
    "app-shell": "You need to enable JavaScript to run this app.",
    "framework-default": (
        "We're sorry but this app doesn't work properly without JavaScript enabled. "
        "Please enable it to continue."
    ),
    "unsupported-browser": (
        "Unsupported browser. Your browser is not supported. Please update to a modern browser."
    ),
    "this-site": "This site requires JavaScript.",
    "disabled": "JavaScript is disabled. Please enable it to continue.",
    "named-browsers": "Your browser is out of date. Please use Chrome or Firefox.",
}


@pytest.mark.parametrize("name", list(SCRIPT_REQUIRED))
def test_a_page_that_only_asks_for_javascript_or_another_browser_is_not_ok(name: str) -> None:
    doc = read("<title>App</title>", f'<div id="root"><p>{SCRIPT_REQUIRED[name]}</p></div>')
    assert doc.status == "error", doc.markdown
    assert doc.block is not None and doc.block.kind == "not_rendered"
    assert not doc.markdown


def test_help_about_javascript_and_a_short_page_with_a_notice_stay_ok() -> None:
    help_page = read(
        "<title>Turn on JavaScript</title>",
        "<main><h1>Turn on JavaScript</h1><p>Please enable JavaScript in your browser to use "
        "the editor. Open the menu, choose Settings, then Privacy and security, then Site "
        "settings, and allow scripts for this site. Reload the page when you are done.</p></main>",
    )
    map_page = read(
        "<title>Visit us</title>",
        "<main><h1>Visit us</h1><p>We are at the end of the high street, next to the bakery. "
        "Parking is behind the building. This map requires JavaScript.</p></main>",
    )
    assert help_page.ok and "Settings" in help_page.markdown
    assert map_page.ok and "bakery" in map_page.markdown


@pytest.mark.parametrize(
    ("title", "sentence"),
    [
        ("CSS menu", "A dropdown menu that works without JavaScript."),
        ("Contact", "Please use email or phone."),
        ("Star rating", "This widget requires JavaScript and weighs 2 kB."),
        ("Version 2.1", "The search page no longer needs JavaScript."),
        ("Requirements", "Some knowledge of JavaScript is required."),
        ("Booking", "Please try our newer form."),
    ],
)
def test_a_short_page_about_javascript_or_a_choice_is_not_the_notice(
    title: str, sentence: str
) -> None:
    doc = read(f"<title>{title}</title>", f"<main><h1>{title}</h1><p>{sentence}</p></main>")
    assert doc.ok, doc.block
    assert sentence in doc.markdown


_BOX = '<div class="h-captcha"></div>'
_ASKED = (
    "<h1>Pebble Forum</h1><p>Your provider is on a list. Contact it to avoid extra checks.</p>"
    "<strong>Human Verification</strong><p>Please tick the checkbox that you see below. This "
    f"process is used to prevent automated spam bots.</p>{_BOX}"
)


def test_a_check_that_asks_for_a_ticked_box_under_the_name_of_the_site_is_reported() -> None:
    doc = read("<title>Pebble Forum</title>", _ASKED)
    assert doc.status == "blocked" and doc.block is not None and doc.block.kind == "waf_generic"


def test_a_page_with_a_check_beside_its_own_text_is_read() -> None:
    contact = (
        "<h1>Pebble Forum</h1><p>Write to the harbour office, Pier 4, or call 555 0100.</p>"
        f"<strong>Human Verification</strong>{_BOX}"
    )
    assert read("<title>Contact</title>", contact).status == "ok"
    assert read("<title>Pebble Forum</title>", _ASKED + f"<p>{LOREM * 8}</p>").status == "ok"


@pytest.mark.parametrize(
    "words",
    [
        "\u8f7d\u5165\u4e2d ...",
        "Cargando\u2026",
        "\u0417\u0430\u0433\u0440\u0443\u0437\u043a\u0430...",
        "Pebble Loading ...",
    ],
)
def test_a_page_that_only_says_it_is_loading_in_any_language_has_no_content(words: str) -> None:
    doc = read("<title>Pebble</title>", f"<div>Pebble</div><div>{words}</div>")
    assert doc.status == "error" and doc.block is not None and doc.block.kind == "not_rendered"


def test_a_short_page_that_mentions_loading_is_read() -> None:
    assert read("<title>Pier</title>", "<p>Loading dock closed until Monday</p>").status == "ok"
