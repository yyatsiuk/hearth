"""What identifies a page address: query bytes the server sees and the fragment that routes.

A query is the server's own text, so only tracking components are removed and every other
byte is kept. A fragment that starts `/` or `!` is a client-side route (`#/north`, `#!/south`):
the page script draws a different page for each, so it is part of the address; any other
fragment (`#section`) only scrolls.
"""

import pytest

from hearth.text.links import clean_url
from hearth.text.urls import normalize_url, route_fragment


@pytest.mark.parametrize(
    ("fragment", "route"),
    [
        ("/north", "/north"),
        ("/", "/"),
        ("!/south", "!/south"),
        ("!south", "!south"),
        ("/a?b=1#c", "/a?b=1#c"),
        ("section", ""),
        ("", ""),
        ("page=2", ""),
        (":~:text=north", ""),
        ("%2Fnorth", ""),
        ("top/bottom", ""),
    ],
)
def test_only_a_fragment_that_starts_a_route_is_a_route(fragment: str, route: str) -> None:
    assert route_fragment(fragment) == route


def test_normalize_url_keeps_a_route_only_when_asked() -> None:
    url = "https://EXAMPLE.com:443/app.html?utm_source=x&a=1#/north"
    assert normalize_url(url) == "https://example.com/app.html?a=1"
    assert normalize_url(url, keep_route=True) == "https://example.com/app.html?a=1#/north"
    assert normalize_url("https://example.com/a#!/b/c", keep_route=True) == (
        "https://example.com/a#!/b/c"
    )
    # An in-page anchor never identifies another page.
    assert normalize_url("https://example.com/a#section", keep_route=True) == (
        "https://example.com/a"
    )
    assert normalize_url("https://example.com/a#", keep_route=True) == "https://example.com/a"


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/route.txt?q=East%20Bay",
        "https://example.com/route.txt?q=East+Bay",
        "https://example.com/route.txt?q=%E9",
        "https://example.com/route.txt?q=%EF%BF%BD",
        "https://example.com/route.txt?q=a%2Fb&r=%3D%26",
        "https://example.com/route.txt?q=%e9&r=x%2b",
        "https://example.com/route.txt?q=caf\u00e9",
        "https://example.com/route.txt?q&r=&=v",
        "https://example.com/route.txt?a=1&&b=2&",
        "https://example.com/route.txt?q=a;b=c",
        "https://example.com/p#/north",
        "https://example.com/p?q=x%20y#!/south",
    ],
)
def test_clean_url_keeps_every_byte_the_server_receives(url: str) -> None:
    assert clean_url(url) == url


def test_clean_url_removes_only_tracking_components_from_the_raw_query() -> None:
    assert clean_url("https://Example.com/a?utm_source=x&q=East%20Bay&fbclid=y&mc_eid=1") == (
        "https://example.com/a?q=East%20Bay"
    )
    assert clean_url("https://example.com/a?q=%E9&gclid=g") == "https://example.com/a?q=%E9"
    assert clean_url("https://example.com/a?mc_cid=1&UTM_Medium=x") == "https://example.com/a"
    # A tracking key written with an escape is still a tracking key; its neighbours are untouched.
    assert clean_url("https://example.com/a?utm%5Fsource=x&q=a%20b") == (
        "https://example.com/a?q=a%20b"
    )
    assert clean_url("../p?utm_term=1&k=a+b", "https://example.com/d/e/") == (
        "https://example.com/d/p?k=a+b"
    )
    # A value that merely contains a tracking word is the page's own.
    assert clean_url("https://example.com/a?q=utm_source%3Dx") == (
        "https://example.com/a?q=utm_source%3Dx"
    )


def test_the_address_a_read_starts_from_is_the_address_the_cache_and_policy_compare() -> None:
    url = "https://example.com/route.txt?q=East%20Bay&utm_source=x"
    cleaned = clean_url(url)
    assert cleaned == "https://example.com/route.txt?q=East%20Bay"
    # Cleaning twice changes nothing, and normalize_url makes the same promise.
    assert clean_url(cleaned) == cleaned
    assert normalize_url(url) == cleaned


@pytest.mark.parametrize(
    "value", ["", "  ", "javascript:void(0)", "https://u:p@example.com/", "#x"]
)
def test_clean_url_still_refuses_what_is_not_a_readable_address(value: str) -> None:
    assert clean_url(value) is None
