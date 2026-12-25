"""A vendor's check window over a page that had not arrived is the answer, not the page's menu."""

from datetime import UTC, datetime

import pytest

from hearth.engine.detect.check_window import behind_check
from hearth.engine.document.assemble import from_snapshot
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect
from hearth.models import Document, ScrapeOptions

VENDORS = [
    ("perimeterx", {"id": "px-captcha-modal"}),
    ("perimeterx", {"class": "px-captcha-background"}),
    ("perimeterx", {"class": "px-block"}),
    ("perimeterx", {"src": "https://check.perimeterx.net/x"}),
    ("datadome", {"src": "https://geo.captcha-delivery.com/captcha/"}),
    ("datadome", {"id": "datadome-captcha"}),
    ("akamai", {"class": "akamai-error"}),
    ("akamai", {"class": "akamai-reference"}),
    ("akamai", {"src": "https://errors.edgesuite.net/x"}),
    ("cloudflare_challenge", {"class": "cf-chl-widget"}),
]
WHOLE = Rect(0, 0, 1280, 900)
SMALL = Rect(900, 700, 300, 80)
# The menu and the footer alone pass the detector's limit for a short page.
MENU = Node(
    "nav",
    rect=Rect(0, 0, 1280, 200),
    children=tuple(
        Node(
            "a",
            {"href": f"/department/{n}"},
            rect=WHOLE,
            children=(Node("#text", text=f"Garden tools department {n}", rect=WHOLE),),
        )
        for n in range(120)
    ),
)


def paragraphs(count: int) -> tuple[Node, ...]:
    text = "The lamp stands on the pier and is lit by the keeper every evening before the tide."
    return tuple(
        Node("p", rect=WHOLE, children=(Node("#text", text=f"{text} {n}", rect=WHOLE),))
        for n in range(count)
    )


def page(
    window: dict[str, str],
    *,
    count: int = 3,
    rect: Rect | None = WHOLE,
    styles: dict[str, str] | None = None,
    around: dict[str, str] | None = None,
) -> tuple[Document, PageSnapshot]:
    cover = Node("div", window, rect=rect, styles=styles or {"position": "fixed"})
    if around is not None:
        cover = Node("div", rect=rect, styles=around, children=(cover,))
    heading = Node("h1", rect=WHOLE, children=(Node("#text", text="Harbour lamp", rect=WHOLE),))
    main = Node("main", rect=WHOLE, children=(heading, *paragraphs(count)))
    body = Node("body", rect=WHOLE, children=(MENU, main, cover))
    snapshot = PageSnapshot(
        "https://example.com/lamp",
        "https://example.com/lamp",
        Node("html", rect=WHOLE, children=(body,)),
        http_status=200,
        title="Harbour lamp",
        captured_at=datetime.now(UTC),
    )
    return from_snapshot(snapshot, ScrapeOptions()), snapshot


@pytest.mark.parametrize(("kind", "window"), VENDORS)
def test_little_text_under_a_check_window_is_a_refusal(kind: str, window: dict[str, str]) -> None:
    document, snapshot = page(window)
    assert document.ok, document.block
    refused = behind_check(document, snapshot)
    assert refused.status == "blocked" and refused.block and refused.block.kind == kind
    assert not refused.markdown and refused.stats.words == 0
    assert "covers the page" in refused.block.evidence and refused.block.suggestion


@pytest.mark.parametrize(("kind", "window"), VENDORS)
def test_a_page_read_whole_under_such_a_window_stays(kind: str, window: dict[str, str]) -> None:
    document, snapshot = page(window, count=40)
    assert document.ok and behind_check(document, snapshot) is document


@pytest.mark.parametrize(
    ("window", "changes"),
    [
        ({"id": "newsletter-modal"}, {}),
        ({"id": "px-captcha"}, {"rect": SMALL}),
        ({"id": "px-captcha"}, {"rect": None}),
        ({"id": "px-captcha"}, {"styles": {"position": "static"}}),
        ({"id": "px-captcha"}, {"styles": {"position": "fixed", "visibility": "hidden"}}),
        ({"id": "px-captcha"}, {"around": {"position": "fixed", "opacity": "0"}}),
    ],
)
def test_only_a_shown_check_that_lies_over_the_page_counts(
    window: dict[str, str], changes: dict[str, object]
) -> None:
    document, snapshot = page(window, **changes)  # type: ignore[arg-type]
    assert document.ok and behind_check(document, snapshot) is document


def test_a_window_inside_a_fixed_frame_of_the_page_counts() -> None:
    document, snapshot = page(
        {"src": "https://geo.captcha-delivery.com/captcha/"},
        styles={"position": "static"},
        around={"position": "fixed"},
    )
    assert behind_check(document, snapshot).status == "blocked"


FRAMES = [
    "https://www.google.com/recaptcha/api2/anchor?k=a",
    "https://www.recaptcha.net/recaptcha/enterprise/anchor?k=a",
    "https://newassets.hcaptcha.com/captcha/v1/a/static/hcaptcha.html#frame=checkbox",
    "https://challenges.cloudflare.com/turnstile/v0/a",
]


def text(words: str) -> Node:
    return Node("#text", text=words, rect=SMALL)


def box(src: str, *, checkbox: bool = True, outside: str = "") -> tuple[Document, PageSnapshot]:
    mark = {"role": "checkbox"} if checkbox else {}
    inner = Node("body", rect=SMALL, children=(Node("span", mark, rect=SMALL), text("I am here")))
    frame = Node("iframe", {"src": src}, rect=SMALL, children=(inner,))
    holder = Node("div", rect=WHOLE, children=(frame,))
    extra = (Node("p", rect=WHOLE, children=(text(outside),)),) if outside else ()
    body = Node("body", rect=WHOLE, children=(*extra, holder))
    snapshot = PageSnapshot(
        "https://example.com/door",
        "https://example.com/door",
        Node("html", rect=WHOLE, children=(body,)),
        http_status=200,
        title="example.com",
        captured_at=datetime.now(UTC),
    )
    return from_snapshot(snapshot, ScrapeOptions()), snapshot


@pytest.mark.parametrize("src", FRAMES)
def test_a_page_that_holds_only_a_checkbox_to_tick_is_a_check(src: str) -> None:
    document, snapshot = box(src)
    assert document.ok, document.block
    refused = behind_check(document, snapshot)
    assert refused.status == "blocked" and refused.block and not refused.markdown
    assert refused.block.kind == "verification_widget" and refused.block.suggestion


@pytest.mark.parametrize(
    ("src", "changes"),
    [
        (FRAMES[0], {"outside": "Open daily."}),
        (FRAMES[0], {"checkbox": False}),
        ("https://player.example.com/anchor", {}),
    ],
)
def test_a_short_page_with_text_of_its_own_or_no_box_to_tick_stays(
    src: str, changes: dict[str, object]
) -> None:
    document, snapshot = box(src, **changes)  # type: ignore[arg-type]
    assert document.ok and behind_check(document, snapshot) is document
