from datetime import UTC, datetime

import pytest

from hearth.engine.direct.client import RawResource
from hearth.engine.http_first import extract
from hearth.engine.http_first.agreement import agreement, words
from hearth.engine.http_first.checks import document_verdict, plain_verdict
from hearth.engine.http_first.extract import TooLarge, layout_free_snapshot, read_plain
from hearth.engine.snapshot.page import walk
from hearth.models import ScrapeOptions

URL = "https://example-forum.com/guide"
PROSE = "".join(
    f"<p>Step {i}. The operator drains the queue, checks the replica lag and only then "
    "promotes the standby, writing each decision into the change log.</p>"
    for i in range(6)
)


def response(
    html: str | bytes,
    *,
    status: int = 200,
    content_type: str = "text/html; charset=utf-8",
    headers: dict[str, str] | None = None,
) -> RawResource:
    body = html.encode() if isinstance(html, str) else html
    return RawResource(
        URL,
        URL,
        status,
        {"content-type": content_type, **(headers or {})},
        body,
        datetime.now(UTC),
    )


def page(body: str, head: str = "<title>Failover guide</title>") -> str:
    return f"<!doctype html><html><head>{head}</head><body>{body}</body></html>"


def test_the_distiller_removes_navigation_footer_and_hidden_markup() -> None:
    html = page(
        "<nav><a href='/a'>Home</a> <a href='/b'>Pricing</a></nav>"
        f"<main><h1>Failover guide</h1>{PROSE}"
        "<div hidden>Hidden attribute text</div>"
        "<div style='display: none'>Inline display none text</div>"
        "<div style='visibility:hidden'>Invisible text</div>"
        "<dialog><p>Closed dialog text</p></dialog>"
        "<details><summary>More</summary><p>Revealable details text</p></details>"
        "</main><footer>Copyright footer text</footer>"
        "<script>var verify = 'verify you are human';</script>"
    )
    document = read_plain(response(html), ScrapeOptions())
    assert document.ok and document.tier == "direct"
    assert document.meta["html_source"] == "http_first"
    assert "# Failover guide" in document.markdown
    assert "promotes the standby" in document.markdown
    assert "Revealable details text" in document.markdown
    for absent in (
        "Pricing",
        "Hidden attribute",
        "Inline display none",
        "Invisible text",
        "Closed dialog",
        "Copyright footer",
        "verify you are human",
    ):
        assert absent not in document.markdown
    assert document_verdict(document) is None


def test_script_and_head_text_is_not_visible_to_block_detection() -> None:
    snapshot = layout_free_snapshot(
        response(page(PROSE, head="<title>t</title><script>Just a moment...</script>"))
    )
    for node in walk(snapshot.root):
        if node.tag == "#text" and "Just a moment" in node.text:
            assert node.rect is None
    assert snapshot.title == "t"


def test_a_shell_that_shows_no_text_goes_to_the_browser() -> None:
    shell = page("<div id='root'></div><script src='/app.js'></script>")
    document = read_plain(response(shell), ScrapeOptions())
    # No text at all is a page that did not render (detect.rendered_nothing), not a thin one.
    assert document_verdict(document) == "not_rendered"


def test_a_plain_read_of_hidden_text_goes_to_the_browser() -> None:
    # The noscript view is a last resort: the browser may show the page itself.
    view = "".join(f"<p>Reply {i}: the pump was replaced and runs again.</p>" for i in range(12))
    body = f"<main><h1>Garden pumps</h1><p>Forum home</p></main><noscript>{view}</noscript>"
    document = read_plain(response(page(body)), ScrapeOptions())
    assert document.ok and "Reply 11" in document.markdown
    assert document_verdict(document) == "hidden_text"


def test_a_plain_read_of_an_article_hidden_below_a_banner_goes_to_the_browser() -> None:
    # The banner shows 30 words, the article waits at opacity 0 for a script: a plain read
    # may use the text but must not stand for the page.
    banner = "<p>" + " ".join(f"banner{i}" for i in range(30)) + "</p>"
    article = "".join(
        f"<p>Reply {i}: the pump was replaced and runs again after the filter was cleaned "
        "and the seals were greased by the owner on a quiet weekend afternoon.</p>"
        for i in range(12)
    )
    body = f"{banner}<section style='opacity:0'><h1>Garden pumps</h1>{article}</section>"
    document = read_plain(response(page(body)), ScrapeOptions())
    assert document.ok and "Reply 11" in document.markdown
    assert document_verdict(document) == "hidden_text"


def test_declared_and_sniffed_charsets_are_honoured() -> None:
    latin = page("<h1>Café crème</h1>" + PROSE).encode("latin-1")
    declared = read_plain(
        response(latin, content_type="text/html; charset=iso-8859-1"), ScrapeOptions()
    )
    assert "Café crème" in declared.markdown
    sniffed = page("<h1>Café crème</h1>" + PROSE, head="<meta charset='windows-1252'>")
    document = read_plain(
        response(sniffed.encode("cp1252"), content_type="text/html"), ScrapeOptions()
    )
    assert "Café crème" in document.markdown


def test_an_xml_declaration_and_nul_bytes_do_not_break_parsing() -> None:
    html = "<?xml version='1.0' encoding='utf-8'?>" + page("<h1>Guide\x00</h1>" + PROSE)
    assert "promotes the standby" in read_plain(response(html), ScrapeOptions()).markdown


def test_deep_nesting_is_flattened_not_fatal() -> None:
    html = page("<div>" * 300 + PROSE + "</div>" * 300)
    assert "promotes the standby" in read_plain(response(html), ScrapeOptions()).markdown


def test_too_many_elements_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(extract, "MAX_ELEMENTS", 20)
    with pytest.raises(TooLarge):
        layout_free_snapshot(response(page("<span>x</span>" * 50)))


def test_image_and_svg_boxes_come_from_their_attributes() -> None:
    html = page(
        PROSE
        + "<img src='/chart.png' alt='Replica lag' width='640' height='320'>"
        + "<img src='/icon.png' alt='icon'>"
        + "<svg viewBox='0 0 600 300'><text>Primary</text><text>Standby</text>"
        "<text>Witness</text></svg>"
    )
    document = read_plain(response(html), ScrapeOptions())
    assert "[Image: Replica lag]" in document.markdown
    assert "icon" not in document.markdown
    assert "Diagram text: Primary · Standby · Witness" in document.markdown


@pytest.mark.parametrize(
    ("status", "headers", "content_type", "body", "reason"),
    [
        (200, {}, "text/html", PROSE, None),
        (200, {}, "application/xhtml+xml", PROSE, None),
        (403, {}, "text/html", PROSE, "http_403"),
        (429, {}, "text/html", PROSE, "http_429"),
        # A 2xx is the page whatever its rate headers say; Reddit sends Retry-After on every
        # page (policy/throttle.py asks_to_wait).
        (200, {"retry-after": "30"}, "text/html", PROSE, None),
        (200, {"x-ratelimit-remaining": "0"}, "text/html", PROSE, None),
        (503, {"retry-after": "30"}, "text/html", PROSE, "http_503"),
        (200, {"cf-mitigated": "challenge"}, "text/html", PROSE, "challenge"),
        (200, {}, "application/json", "{}", "not_html"),
        (200, {}, "text/html", "   ", "empty"),
        (200, {"refresh": "0; url=/next"}, "text/html", PROSE, "refresh"),
        (200, {"content-disposition": "attachment"}, "text/html", PROSE, "attachment"),
        (
            200,
            {},
            "text/html",
            "<meta http-equiv='refresh' content='0; url=/next'>" + PROSE,
            "meta_refresh",
        ),
    ],
)
def test_response_sanity_check(
    status: int, headers: dict[str, str], content_type: str, body: str, reason: str | None
) -> None:
    raw = response(body, status=status, content_type=content_type, headers=headers)
    assert plain_verdict(raw) == reason


def test_a_challenge_page_served_with_200_is_not_served() -> None:
    challenge = page(
        "<h1>Just a moment...</h1><p>Checking your browser.</p>",
        head="<title>Just a moment...</title>",
    )
    document = read_plain(response(challenge), ScrapeOptions())
    assert document_verdict(document) == "cloudflare_challenge"


def test_agreement_counts_missing_content_and_extra_furniture() -> None:
    sentences = [f"sentence {i} about replica lag and failover." for i in range(40)]
    article = " ".join(sentences)
    assert agreement(article, article).score == 1.0
    half = agreement(article, " ".join(sentences[:20]))
    assert half.precision == 1.0 and 0.45 < half.recall < 0.55
    furniture = " ".join(f"menu item {i} pricing careers blog" for i in range(40))
    noisy = agreement(article, article + " " + furniture)
    assert noisy.recall == 1.0 and 0.45 < noisy.precision < 0.55
    assert noisy.score == noisy.precision
    assert agreement(article, "").score == 0.0


def test_agreement_ignores_link_targets_markup_and_case() -> None:
    browser = "## Setup\n\nRead the [Replica Guide](https://a.example/x?utm=1) before you start."
    plain = "Setup\n\nread the [replica guide](https://a.example/x) before you **start**."
    assert agreement(browser, plain).score == 1.0


def test_cjk_characters_are_units() -> None:
    assert words("数据库复制 lag") == ("数", "据", "库", "复", "制", "lag")


def test_a_page_without_a_body_tag_keeps_its_content() -> None:
    # libxml2 leaves <header> and <main> in <head> when <body> is omitted (danluu.com).
    html = (
        "<!DOCTYPE html><html lang=en><meta charset=utf-8><title>Bloat</title>"
        "<style>p{margin:0}</style><header><a href='/'>Home</a></header>"
        f"<main><h1>Bloat</h1>{PROSE}</main>"
    )
    document = read_plain(response(html), ScrapeOptions())
    assert "promotes the standby" in document.markdown and document_verdict(document) is None
