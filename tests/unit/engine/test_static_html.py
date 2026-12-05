from datetime import UTC, datetime

import pytest

from hearth.engine.direct.client import RawResource
from hearth.engine.direct.static_html import read_html
from hearth.models import ScrapeOptions

_URL = "https://example.org/release/"
_PROSE = (
    "Workers fetch messages in order and record each result before acknowledging it. "
    "If the connection closes, another worker can resume from the last saved position. "
    "The same message can arrive twice, so the consumer records a stable identifier and "
    "checks whether the work already finished before it changes the account balance. "
    "The project keeps a history of each attempt so operators can compare their results."
)
_MAIN = f"<article><h1>Delivery guarantees</h1><p>{_PROSE}</p></article>"


def raw(body: str, status: int = 200, **headers: str) -> RawResource:
    return RawResource(
        _URL,
        _URL,
        status,
        {"content-type": "text/html", **headers},
        body.encode(),
        datetime.now(UTC),
    )


def test_semantic_html_preserves_markdown_structure_links_and_article_credits() -> None:
    html = f"""<!DOCTYPE html><html lang="en"><head><title>Release notes</title>
        <base href="/docs/"><meta name="author" content="Fixture editors"></head><body>
        <nav><a href="/index">Site menu</a></nav><main>
        <article><h1>Changes</h1><p>{_PROSE} <a href="retry">Retry details</a>.</p>
        <ul><li>First author</li><li>Second author</li></ul>
        <pre><code>def run():\n    return 3</code></pre>
        <table><tr><th>Worker</th><th>State</th></tr><tr><td>A</td><td>Ready</td></tr></table>
        <footer>Reviewed by the on-call maintainer</footer></article>
        <section id="comments"><p>The reader explains the edge case.</p></section>
        </main></body></html>"""
    doc = read_html(raw(html), ScrapeOptions())
    assert doc and doc.ok and doc.content_type == "html" and doc.tier == "direct"
    assert doc.title == "Release notes" and doc.meta["html_source"] == "http"
    assert doc.meta["author"] == "Fixture editors"
    for part in (
        "# Changes",
        "[Retry details](https://example.org/docs/retry)",
        "- Second author",
        "def run():\n    return 3",
        "| A | Ready |",
        "Reviewed by the on-call maintainer",
        "The reader explains the edge case.",
    ):
        assert part in doc.markdown
    assert "Site menu" not in doc.markdown and "https://example.org/index" in doc.links
    without_links = read_html(raw(html), ScrapeOptions(include_links=False))
    assert without_links and "](" not in without_links.markdown


@pytest.mark.parametrize(
    "options",
    [
        ScrapeOptions(screenshots=True),
        ScrapeOptions(wait_for=".ready"),
        ScrapeOptions(mode="full"),
        ScrapeOptions(include_images=True),
    ],
)
def test_browser_only_requests_defer(options: ScrapeOptions) -> None:
    assert read_html(raw(_MAIN), options) is None


@pytest.mark.parametrize(
    "html",
    [
        "<main><h1>Dashboard</h1><p>Loading…</p></main>",
        f"<div>{_PROSE}</div>",
        _MAIN + "<section class='comments'><p>Reader note.</p></section>",
        _MAIN + "<script>renderRemainingComments();</script>",
        _MAIN.replace("</article>", "<section hidden>Unreleased detail</section></article>"),
        _MAIN.replace("</article>", "<iframe src='/replies'></iframe></article>"),
        _MAIN.replace("</article>", "<img alt='System diagram' src='/chart'></article>"),
        _MAIN.replace("</article>", "<svg><text>System diagram</text></svg></article>"),
        _MAIN + "<meta http-equiv='refresh' content='0; url=/reader'>",
        "<div>" * 160 + _MAIN + "</div>" * 160,
        _MAIN[:-10],
        "<![not-a-declaration]>" + _MAIN,
    ],
)
def test_uncertain_partial_dynamic_or_ambiguous_pages_defer(html: str) -> None:
    assert read_html(raw(html), ScrapeOptions()) is None


@pytest.mark.parametrize(
    ("page", "status", "headers", "expected"),
    [
        ("<title>Just a moment...</title><p>Checking your browser</p>", 200, {}, "blocked"),
        ("<title>Sign In</title><form><input type='password'></form>", 200, {}, "login_wall"),
        (_MAIN, 200, {"cf-mitigated": "challenge"}, "blocked"),
        (_MAIN, 429, {"retry-after": "60"}, "blocked"),
    ],
)
def test_server_refusals_have_no_content(
    page: str, status: int, headers: dict[str, str], expected: str
) -> None:
    doc = read_html(raw(page, status, **headers), ScrapeOptions())
    assert doc and doc.status == expected and not doc.markdown and doc.block
    assert doc.meta["html_source"] == "http"


def test_rejects_truncated_or_non_html_responses() -> None:
    assert read_html(raw(_MAIN, 206), ScrapeOptions()) is None
    assert read_html(raw(_MAIN, 200, **{"content-type": "text/plain"}), ScrapeOptions()) is None
    assert read_html(raw(_MAIN + " " * 1_200_000), ScrapeOptions()) is None


def test_single_heading_manual_keeps_intro_and_separate_terms_with_optional_end_tags() -> None:
    # Older HTML manuals put prose directly in body and omit optional p/dt/dd end tags.
    html = f"""<html><head><title>Manual</title><link rel="icon" href="icon.svg"></head>
        <body><nav><a href="/start">Site menu</a></nav><h1>Manual</h1>{_PROSE}
        <p>Our terminology follows:
        <dl><dt>First term<dd>First meaning<dt>Second term<dd>Second meaning</dl>
        <footer><a href="/privacy">Privacy policy</a> | <a href="/contact">Contact</a></footer>
        </body></html>"""
    doc = read_html(raw(html), ScrapeOptions())
    assert doc and doc.ok
    assert "# Manual" in doc.markdown and _PROSE in doc.markdown
    assert "**First term**\n\nFirst meaning\n\n**Second term**\n\nSecond meaning" in doc.markdown
    assert "Site menu" not in doc.markdown and "Privacy policy" not in doc.markdown


def test_author_or_comments_in_a_footer_outside_the_article_still_need_chrome() -> None:
    legal = "<footer><a href='/terms'>Terms of use</a></footer>"
    assert read_html(raw(_MAIN + legal), ScrapeOptions()) is not None
    for outside in ("Reviewed by Lee", "A reader adds context to this decision."):
        html = f"{_MAIN}<footer><p>{outside}</p></footer>"
        assert read_html(raw(html), ScrapeOptions()) is None


def test_body_with_multiple_heading_sections_or_only_link_text_needs_chrome() -> None:
    assert (
        read_html(raw(f"<body><h1>One</h1><h1>Two</h1><p>{_PROSE}</p></body>"), ScrapeOptions())
        is None
    )
    assert (
        read_html(
            raw(f"<body><h1>Links</h1><p><a href='/all'>{_PROSE}</a></p></body>"), ScrapeOptions()
        )
        is None
    )


def test_simple_inline_text_alignment_and_emphasis_need_no_browser() -> None:
    html = _MAIN.replace("<p>", "<p style='text-align: center; font-weight: bold'>")
    assert read_html(raw(html), ScrapeOptions()) is not None
    for style in ("display:none", "color:transparent", "font-size:0", "opacity:.1", "all:initial"):
        assert read_html(raw(_MAIN.replace("<p>", f"<p style='{style}'>")), ScrapeOptions()) is None


def test_a_footer_with_linked_authors_or_citations_is_not_an_auxiliary_menu() -> None:
    metadata = "<footer><a rel='author' href='/staff/editor'>Lina Field</a></footer>"
    assert read_html(raw(_MAIN + metadata), ScrapeOptions()) is None
    inside = read_html(raw(_MAIN.replace("</article>", metadata + "</article>")), ScrapeOptions())
    assert inside and "[Lina Field](https://example.org/staff/editor)" in inside.markdown


@pytest.mark.parametrize("status", [400, 405, 415])
def test_ambiguous_http_error_can_identify_a_wall_but_cannot_supply_an_article(status: int) -> None:
    assert read_html(raw(_MAIN, status), ScrapeOptions()) is None
    protected = read_html(
        raw("<title>Sign In</title><p>Log in to continue.</p>", status), ScrapeOptions()
    )
    assert protected and protected.status == "login_wall" and not protected.markdown


@pytest.mark.parametrize(
    "rendered_markup",
    [
        "<title>Guide</title><script></script><p hidden>Page not found</p>",
        '<title>Sign In</title><link rel="stylesheet" href="/app.css"><p>Shell</p>',
        '<title>Guide</title><div hidden role="dialog">'
        "Before you continue, consent required.</div>",
        "<title>Guide</title><script></script><p hidden>Prove your humanity</p>",
        "<title>Guide</title><script></script><p hidden>Subscribe to continue reading</p>",
        "<title>Security Check</title><p hidden>Complete the security check to continue</p>",
    ],
)
def test_unrendered_application_templates_cannot_supply_a_terminal_visible_verdict(
    rendered_markup: str,
) -> None:
    assert read_html(raw(rendered_markup), ScrapeOptions()) is None


@pytest.mark.parametrize(
    ("title", "prompt"),
    [
        ("Verifying your browser", "Complete the check below to continue."),
        ("Security Check - Example Guard", "Complete the security check to continue."),
    ],
)
def test_standalone_verification_with_a_script_stays_a_refusal(title: str, prompt: str) -> None:
    html = f'<title>{title}</title><script src="/check.js"></script><p>{prompt}</p>'
    doc = read_html(raw(html), ScrapeOptions())
    assert doc and doc.status == "blocked" and not doc.markdown


def test_dates_come_from_the_same_sources_as_the_other_readers() -> None:
    # The reader's own parser drops <script>; JSON-LD must still outrank the meta tag.
    head = (
        '<script type="application/ld+json">'
        '{"@type": "BlogPosting", "datePublished": "2019-04-16T22:01:01Z"}</script>'
        '<meta property="article:published_time" content="2026-03-27T23:45:25.281Z">'
    )
    doc = read_html(raw(f"<head>{head}</head><body>{_MAIN}</body>"), ScrapeOptions())
    assert doc is not None and doc.ok
    assert doc.meta["published_time"] == "2019-04-16T22:01:01+00:00"


def test_static_product_read_uses_the_same_offer_as_the_browser() -> None:
    head = (
        '<meta property="og:type" content="product"><meta property="og:title" content="Desk lamp">'
        '<meta property="product:price:amount" content="12.75">'
        '<meta property="product:price:currency" content="CAD">'
    )
    page = f"<head>{head}</head><body><main><h1>Desk lamp</h1><p>{_PROSE}</p></main></body>"
    document = read_html(raw(page), ScrapeOptions())
    assert document and document.ok and document.tier == "direct"
    assert (
        "CAD 12.75" in document.markdown and "*Product facts from Open Graph.*" in document.markdown
    )


def test_direct_article_has_the_same_visible_title_date_as_rendered_html() -> None:
    html = (
        "<html><head><title>Delivery guarantees</title></head><body><article>"
        '<h1>Delivery guarantees</h1><div class="post-header">'
        '<span itemprop="datePublished">June 6, 2025</span></div>'
        f"<p>{_PROSE}</p></article></body></html>"
    )
    doc = read_html(raw(html), ScrapeOptions())
    assert doc and doc.meta.get("visible_published") == "2025-06-06"
