"""Public wall verdicts as seen by a caller and by the account-page reader."""

import json
from datetime import UTC, datetime

import pytest

from hearth.engine.detect.checks import passable
from hearth.engine.direct.client import RawResource
from hearth.engine.direct.static_html import read_html
from hearth.engine.http_first.extract import read_plain
from hearth.models import Document, ScrapeOptions
from hearth.output.document import render_document, render_header

URL = "https://example.com/news/bridge"


def read(head: str, body: str) -> Document:
    html = f"<html><head>{head}</head><body>{body}</body></html>"
    raw = RawResource(
        URL, URL, 200, {"content-type": "text/html"}, html.encode(), datetime.now(UTC)
    )
    return read_plain(raw, ScrapeOptions())


@pytest.mark.parametrize(
    ("title", "notice"),
    [
        (
            "Checking your browser - reCAPTCHA",
            "Checking your browser before accessing example.com ... "
            "Click here if you are not automatically redirected after 5 seconds.",
        ),
        ("Verifying your browser | hCaptcha", "Please wait while we verify your browser."),
        ("Please wait...", "Checking your browser before accessing example.com."),
    ],
)
def test_browser_check_withholds_the_notice(title: str, notice: str) -> None:
    doc = read(f"<title>{title}</title>", f"<main>{notice}</main>")
    assert doc.status == "blocked" and doc.block and doc.block.kind == "waf_generic"
    assert passable(doc) and not doc.markdown
    assert "page content" not in render_document(doc)


def test_short_help_article_about_browser_checks_remains_readable() -> None:
    doc = read(
        "<title>Checking your browser - Help</title>",
        "<article><p>Checking your browser before accessing a website is common. "
        "This guide explains how browsers display verification pages.</p></article>",
    )
    assert doc.ok and "guide explains" in doc.markdown


def schema(url: str = URL) -> str:
    data = {
        "@graph": [
            {
                "@type": "NewsArticle",
                "url": url,
                "isAccessibleForFree": False,
                "hasPart": {
                    "@type": "WebPageElement",
                    "isAccessibleForFree": "False",
                    "cssSelector": ".members",
                },
            }
        ]
    }
    return f'<script type="application/ld+json">{json.dumps(data)}</script>'


METER = '<meta property="article:content_tier" content="metered">'
OPEN = "<p>The committee voted to reopen the bridge after reviewing the inspection.</p>"


def paragraphs(count: int) -> str:
    """Distinct paragraphs: the same one repeated is read once."""
    return "".join(
        f"<p>The committee voted to reopen the bridge after reviewing inspection {i}.</p>"
        for i in range(count)
    )


@pytest.mark.parametrize("declaration", [schema(), METER])
def test_publisher_marks_the_excerpt_as_blurred(declaration: str) -> None:
    doc = read(declaration, f'<article><div class="articleBlur">{OPEN}</div></article>')
    assert doc.ok and "possible_paywall" in doc.diagnostics.warnings
    assert "preview" in render_header(doc).lower() and "reopen the bridge" in doc.markdown


def test_subscription_declaration_on_a_complete_read_is_insufficient() -> None:
    doc = read(schema() + METER, f'<article class="members">{OPEN}</article>')
    assert doc.ok and "possible_paywall" not in doc.diagnostics.warnings


@pytest.mark.parametrize(
    ("notice", "first"),
    [
        (
            "You have a preview view of this article while we are checking your access. "
            "When we have confirmed access, the full article content will load.",
            True,
        ),
        ("Continue reading your article with <em>a Daily Journal subscription</em>", False),
    ],
)
def test_the_publishers_own_preview_notice_can_precede_or_follow_the_text(
    notice: str, first: bool
) -> None:
    label = f"<p>{notice}</p>"
    doc = read("", f"<article>{label + OPEN if first else OPEN + label}</article>")
    header = render_header(doc)
    assert "possible_paywall" in doc.diagnostics.warnings
    assert "Likely subscription preview" in header and f"{doc.stats.words} words" in header
    quoted = read("", f"<article><blockquote>{notice}</blockquote>{OPEN}</article>")
    assert "possible_paywall" not in quoted.diagnostics.warnings


def test_paid_article_with_far_less_text_than_the_published_count() -> None:
    count = '<meta property="article:word_count" content="726">'
    body = f"<article>{paragraphs(3)}<p>Copyright 2026. All rights reserved.</p></article>"
    assert "possible_paywall" in read(schema() + count, body).diagnostics.warnings
    for head in ("", count, schema(), schema("https://example.com/other") + count):
        assert "possible_paywall" not in read(head, body).diagnostics.warnings
    complete = read(schema() + count, f"<article>{paragraphs(60)}</article>")
    assert "possible_paywall" not in complete.diagnostics.warnings


def test_paid_metadata_for_a_related_story_does_not_describe_this_page() -> None:
    doc = read(
        schema("https://example.com/another"), f'<article class="articleBlur">{OPEN}</article>'
    )
    assert doc.ok and "possible_paywall" not in doc.diagnostics.warnings


@pytest.mark.parametrize(
    "gate",
    [
        "Subscribe to unlock this article",
        "This post is for paying subscribers only",
    ],
)
def test_article_gate_is_visible_even_when_the_body_ends_cleanly(gate: str) -> None:
    doc = read("", f"<article>{OPEN}<section><h2>{gate}</h2></section></article>")
    assert doc.ok and "possible_paywall" in doc.diagnostics.warnings


def test_paid_part_and_dangling_sentence_identify_a_cutoff() -> None:
    body = "<article><p>The harbour reopened after the committee agreed on</p></article>"
    assert "possible_paywall" in read(schema(), body).diagnostics.warnings
    assert "possible_paywall" not in read("", body).diagnostics.warnings


def test_a_newsletter_offer_beside_a_complete_article_is_not_a_cutoff() -> None:
    footer = "<footer>Subscribe to unlock our weekly newsletter.</footer>"
    doc = read(schema(), f"<article>{OPEN}</article>{footer}")
    assert doc.ok and "possible_paywall" not in doc.diagnostics.warnings


def test_hidden_comments_wall_on_a_free_article_is_not_an_article_wall() -> None:
    comments = '<section hidden class="paywall__comments">Subscribe to comment</section>'
    doc = read(
        '<meta property="article:content_tier" content="free">',
        f"<article>{OPEN}{comments}</article>",
    )
    assert doc.ok and "possible_paywall" not in doc.diagnostics.warnings


@pytest.mark.parametrize(
    "gate",
    [
        '<div class="gate-toast">To read this story, <a>sign in</a>, start a free trial, '
        "or <a>subscribe today</a>.</div>",
        '<section class="restricted-content">Subscribe to the Journal for full access.</section>',
    ],
)
def test_access_offer_follows_the_excerpt(gate: str) -> None:
    assert "possible_paywall" in read("", f"<article>{OPEN}</article>{gate}").diagnostics.warnings


def test_public_static_html_cannot_return_a_clean_clipped_article() -> None:
    html = (
        f'<html><head>{schema()}</head><body><article class="articleBlur">'
        f"<h1>Harbour</h1>{OPEN * 8}</article></body></html>"
    )
    raw = RawResource(
        URL, URL, 200, {"content-type": "text/html"}, html.encode(), datetime.now(UTC)
    )
    doc = read_html(raw, ScrapeOptions())
    assert doc is None or "possible_paywall" in doc.diagnostics.warnings


def test_membership_prompt_before_offer_details_still_marks_long_preview() -> None:
    gate = (
        '<aside class="upgrade-cta"><h2>This post is for paying subscribers only</h2>'
        "<p>Annual and monthly plans available.</p></aside>"
    )
    doc = read("", f"<article>{OPEN * 100}{gate}</article>")
    assert "possible_paywall" in doc.diagnostics.warnings


def test_a_verification_heading_followed_by_an_explanation_remains_an_article() -> None:
    doc = read(
        "<title>Checking your browser</title>",
        "<main>Checking your browser. Here is how to find its version in the Help menu.</main>",
    )
    assert doc.ok and "Help menu" in doc.markdown


def test_instruction_as_the_entire_body_with_an_ordinary_site_title() -> None:
    doc = read("<title>Library</title>", "<main>Please wait while we verify your browser.</main>")
    assert doc.status == "blocked" and passable(doc) and not doc.markdown


def test_paid_comments_do_not_make_a_free_article_a_preview() -> None:
    comments = '<section id="comments"><div class="paywall">Subscribe to comment</div></section>'
    assert (
        "possible_paywall"
        not in read("", f"<article>{OPEN}</article>{comments}").diagnostics.warnings
    )


def test_paid_part_must_name_the_clipped_story_region() -> None:
    data = {
        "@type": "NewsArticle",
        "url": URL,
        "hasPart": {
            "@type": "WebPageElement",
            "isAccessibleForFree": False,
            "cssSelector": ".members",
        },
    }
    head = f'<script type="application/ld+json">{json.dumps(data)}</script>'
    for cls, want in (("articleBlur members", True), ("articleBlur", False)):
        doc = read(head, f'<article class="{cls}">{OPEN}</article>')
        assert ("possible_paywall" in doc.diagnostics.warnings) is want


VERIFY = (
    "<main><h1>Please verify yourself to continue</h1><p>To keep this marketplace a safe "
    "place to buy and sell, we will occasionally ask you to verify yourself. This helps us "
    "to block unauthorized users from entering our site.</p><p>Please verify yourself</p>"
    "<p>View accessibility options for this verification page.</p></main>"
)


def test_a_security_measure_page_asking_to_verify_yourself_is_a_check() -> None:
    doc = read("<title>Security Measure | Marketplace</title>", VERIFY)
    assert doc.status == "blocked" and doc.block and doc.block.kind == "waf_generic"
    assert passable(doc) and not doc.markdown


@pytest.mark.parametrize(
    ("title", "body"),
    [
        # The same words under an ordinary title: a help article, not the check itself.
        ("How we protect accounts | Marketplace", VERIFY),
        # The security title on a page that does not ask the visitor for anything.
        (
            "Security Measure | Marketplace",
            "<article><h1>Security measures we take</h1><p>We encrypt every payment and "
            "review listings before they appear. This page lists the measures that protect "
            "buyers and sellers.</p></article>",
        ),
    ],
)
def test_the_title_or_the_request_alone_is_not_a_check(title: str, body: str) -> None:
    doc = read(f"<title>{title}</title>", body)
    assert doc.status == "ok" and doc.markdown


def test_a_page_titled_as_a_request_to_confirm_you_are_human_is_a_check() -> None:
    doc = read(
        "<title>Let's confirm you are human</title>",
        "<main><h1>Let's confirm you are human</h1><p>Complete the security check before "
        "continuing. This step verifies that you are not a bot.</p></main>",
    )
    assert doc.status == "blocked" and doc.block and doc.block.kind == "waf_generic"
    assert passable(doc) and not doc.markdown


def test_a_long_article_with_that_title_stays_readable() -> None:
    body = (
        "<article><h1>Verify you are human</h1>"
        + "".join(
            f"<p>Paragraph {i}: sites ask visitors to pass a check for many reasons, and this "
            "article explains how the checks work and why they appear so often.</p>"
            for i in range(12)
        )
        + "</article>"
    )
    doc = read("<title>Verify you are human | Explainer</title>", body)
    assert doc.status == "ok" and doc.markdown


def test_abstract_with_access_instructions_keeps_the_excerpt_and_names_the_limit() -> None:
    abstract = f"<article><h2>Abstract</h2>{OPEN}"
    gate = (
        "<h2>Access the full article</h2>"
        "<p>View all access options to continue reading this article.</p>"
    )
    link = '<a href="/private.pdf">Download the full paper</a>'
    doc = read("", abstract + gate + link + "</article>")
    header = render_document(doc, query="wombats").partition("--- page content")[0]
    assert "possible_paywall" in doc.diagnostics.warnings
    assert "abstract is shown" in header.lower() and "requires access" in header.lower()
    assert "reopen the bridge" in doc.markdown
    assert "/private.pdf" not in header

    free = read("", abstract + "<blockquote>" + gate + "</blockquote></article>")
    assert "possible_paywall" not in free.diagnostics.warnings


@pytest.mark.parametrize(
    ("abstract", "notice", "warns"),
    [
        (
            OPEN,
            '<a href="/access">View all access options</a> to continue reading this article.',
            True,
        ),
        ("", "View all access options to continue reading this article.", False),
        (
            '<p><a href="/access">View access options</a></p>',
            "View all access options to continue reading this article.",
            False,
        ),
        (
            "<h3>Related story</h3>" + OPEN,
            "View all access options to continue reading this article.",
            False,
        ),
    ],
)
def test_an_abstract_needs_prose_of_its_own_and_a_visible_access_notice(
    abstract: str, notice: str, warns: bool
) -> None:
    doc = read(
        "",
        f"<article><h2>Abstract</h2>{abstract}<h2>Access the full article</h2>"
        f"<p>{notice}</p></article>",
    )
    assert ("abstract_access_required" in doc.diagnostics.warnings) is warns
