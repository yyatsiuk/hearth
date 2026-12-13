"""W2 keeps a visitor check the ordinary browser can read, and sends walls to W3."""

from __future__ import annotations

import random
from datetime import date
from pathlib import Path
from unittest.mock import Mock

import pytest
from evals.capability import authors, capture
from evals.capability.capture_manual import visitor_check
from evals.capability.network import (
    DownloadFailed,
    Network,
    Page,
    QuotaError,
    Reject,
    RenderFailed,
    Rules,
    TooManyRequests,
)
from evals.capability.pools import LiveSource
from evals.capability.refusing_b3 import admit, automated_blocked
from evals.capability.shops_b3 import PageView

CHECK = Page(
    "https://draw.example/item",
    200,
    {"cf-mitigated": "challenge", "content-type": "text/html"},
    b"<html>Just a moment...</html>",
)
PLAIN = Page(
    "https://draw.example/item",
    200,
    {"content-type": "text/html"},
    b"<html><p>The bolt is grade 8 and the length is 40 mm.</p></html>",
)
LOGIN = Page(
    "https://draw.example/item",
    200,
    {"content-type": "text/html"},
    b"<html>Sign in to read this article. Just a moment...</html>",
)


def _view(text: str, *, login: bool = False) -> PageView:
    return PageView(
        url=CHECK.url,
        title="Bolt",
        specs=(),
        price=None,
        currency=None,
        text=text,
        needs_login=login,
    )


def test_a_challenge_header_is_a_visitor_check() -> None:
    assert visitor_check(CHECK)
    assert not visitor_check(PLAIN)


def test_a_readable_challenge_page_is_kept() -> None:
    text = admit(CHECK, _view("The bolt is grade 8 and the length is 40 mm."))
    assert "grade 8" in text


def test_a_login_page_is_not_a_refusing_task() -> None:
    with pytest.raises(Reject, match="login or paywall"):
        admit(LOGIN, _view("Sign in to read this article.", login=True))


def test_a_page_chromium_can_read_never_opens_the_gold_window() -> None:
    assert automated_blocked("Just a moment...")
    assert not automated_blocked("The bolt is grade 8 and the length is 40 mm.")
    source = LiveSource.__new__(LiveSource)
    source.chromium = lambda _url: {"text": "The bolt is grade 8 and the length is 40 mm."}

    def _window(_url: str) -> PageView:
        raise AssertionError("gold window opened")

    source.page_view = _window
    with pytest.raises(Reject, match="not a visitor check"):
        source._refusing("https://draw.example/item", random.Random(0), {})


def test_a_page_without_a_check_is_rejected() -> None:
    with pytest.raises(Reject, match="not a visitor check"):
        admit(PLAIN, _view("The bolt is grade 8 and the length is 40 mm."))
    with pytest.raises(Reject, match="ordinary browser"):
        admit(CHECK, _view("  "))


def _blocked(*, text: str = "", plain: str = "") -> LiveSource:
    source = LiveSource.__new__(LiveSource)
    source.chromium = lambda _url: {
        "status": 403,
        "text": text,
        "plain_status": 200,
        "plain": plain,
    }
    source.page_view = lambda _url: _view("The bolt is grade 8 and the length is 40 mm.")
    return source


@pytest.mark.parametrize("transport", ["plain", "text"])
def test_w2_rejects_real_text_even_under_a_refusal(transport: str) -> None:
    article = "Access denied. The BOLT is grade 8 and the length..."
    source = _blocked(**{transport: article})
    with pytest.raises(Reject, match="shares"):
        source._refusing(CHECK.url, random.Random(0), {})


@pytest.mark.parametrize("transport", ["plain", "text"])
def test_w2_cannot_ask_for_a_short_answer_shown_by_either_reader(
    tmp_path: Path, transport: str
) -> None:
    source = _blocked(**{transport: "Reference: GRADE\n  8"})
    evidence = source._refusing(CHECK.url, random.Random(0), {}) | {"valid_as_of": "2026-12-12"}

    def writer(_vendor: str, prompt: str, _runtime: Path) -> str:
        assert prompt.startswith(authors.WRITER)
        return '{"question":"Which grade is the bolt?", "gold":"grade 8"}'

    with pytest.raises(Reject, match="no checkable fact"):
        authors.prepare(
            "W2", 1, CHECK.url, evidence, random.Random(0), invoke=writer, runtime=tmp_path
        )


def test_w2_records_both_readers_when_only_the_gold_window_has_the_page() -> None:
    source = _blocked(plain="Just a moment...")
    evidence = source._refusing(CHECK.url, random.Random(0), {})
    assert (evidence["chromium_status"], evidence["chromium_chars"]) == (403, 0)
    assert (evidence["plain_status"], evidence["plain_chars"]) == (200, 16)
    assert "grade 8" in evidence["blocks"][0]


def test_w2_render_failure_pauses_before_opening_gold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = LiveSource(Network(tmp_path, Rules((), frozenset())), date(2026, 12, 12))
    failure = RenderFailed("render failed: TimeoutError")
    monkeypatch.setattr(capture, "webpage", Mock(side_effect=failure))
    source.page_view = Mock(side_effect=AssertionError("gold window opened"))
    with pytest.raises(DownloadFailed) as caught:
        source._refusing(CHECK.url, random.Random(0), {})
    assert caught.value.__cause__ is failure


@pytest.mark.parametrize(
    ("text", "status"),
    [
        ("Press & Hold to confirm you are a human (and not a bot). Reference ID 0", 403),
        ("", 403),
        ("", 429),
        (
            "Pardon Our Interruption. Something about your browser made us think you were a bot.",
            200,
        ),
    ],
)
def test_a_refusal_the_cloudflare_signals_miss_is_a_check(text: str, status: int) -> None:
    # Zillow, G2 and Ticketmaster answered the W2 probe this way on 2026-12-12.
    assert automated_blocked(text, status)


def test_a_long_page_under_a_refusal_word_or_status_is_not_a_check() -> None:
    article = "The bolt is grade 8 and the length is 40 mm. Access denied lists are a topic. " * 40
    assert not automated_blocked(article, 200)
    assert not automated_blocked(article, 403)
    assert not automated_blocked("The bolt is grade 8 and the length is 40 mm.", 200)


def test_a_429_to_the_automated_reader_is_a_refusal_that_opens_the_gold_window() -> None:
    source = LiveSource.__new__(LiveSource)

    def _limited(_url: str) -> dict[str, object]:
        raise TooManyRequests("HTTP 429; pause before resuming the same draw")

    opened: list[str] = []

    def _window(url: str) -> PageView:
        opened.append(url)
        return _view("  ")

    source.chromium = _limited
    source.page_view = _window
    with pytest.raises(Reject, match="ordinary browser"):
        source._refusing("https://draw.example/item", random.Random(0), {})
    assert opened == ["https://draw.example/item"]


def _plain_source(page: Page | Exception) -> tuple[LiveSource, list[str]]:
    source = LiveSource.__new__(LiveSource)
    source.w2_plain_first = True
    rendered: list[str] = []

    def get(url: str) -> Page:
        if isinstance(page, Exception):
            raise page
        return page

    source.net = Mock(get=get)
    source.chromium = lambda url: (
        rendered.append(url)
        or {
            "status": 403,
            "text": "",
            "plain_status": 200,
            "plain": "",
        }
    )
    source.page_view = lambda _url: _view("The bolt is grade 8 and the length is 40 mm.")
    return source, rendered


def test_w2_rejects_a_page_plain_http_reads_without_rendering_it() -> None:
    article = "<p>" + "The bolt is grade 8 and the length is 40 mm. " * 80 + "</p>"
    source, rendered = _plain_source(Page(CHECK.url, 200, {}, article.encode()))
    with pytest.raises(Reject, match="plain HTTP reads the page"):
        source._refusing(CHECK.url, random.Random(0), {})
    assert rendered == []


@pytest.mark.parametrize(
    "page",
    [
        Page("https://draw.example/item", 403, {}, b"<p>Access denied</p>"),
        Page("https://draw.example/item", 200, {}, b"<p>Please verify you are a human</p>"),
        DownloadFailed("transfer stalled"),
    ],
)
def test_w2_renders_when_plain_http_is_refused_or_short(page: Page | Exception) -> None:
    source, rendered = _plain_source(page)
    source._refusing("https://draw.example/item", random.Random(0), {})
    assert rendered == ["https://draw.example/item"]


@pytest.mark.parametrize("status", [503, 567])
def test_a_server_error_to_the_automated_reader_is_a_refusal(status: int) -> None:
    source = LiveSource.__new__(LiveSource)

    def refused(_url: str) -> dict[str, object]:
        raise DownloadFailed(f"HTTP {status}; pause and retry with the same seed")

    source.chromium = refused
    source.page_view = lambda _url: _view("The bolt is grade 8 and the length is 40 mm.")
    evidence = source._refusing("https://draw.example/item", random.Random(0), {})
    assert evidence["page_types"] == ["visitor check"]
    assert (evidence["chromium_status"], evidence["plain_status"]) == (status, status)


def test_a_429_with_a_readable_gold_window_becomes_a_task() -> None:
    source = LiveSource.__new__(LiveSource)

    def limited(_url: str) -> dict[str, object]:
        raise TooManyRequests("HTTP 429; pause before resuming the same draw")

    source.chromium = limited
    source.page_view = lambda _url: _view("The bolt is grade 8 and the length is 40 mm.")
    evidence = source._refusing("https://draw.example/item", random.Random(0), {})
    assert (evidence["chromium_status"], evidence["plain_chars"]) == (429, 0)


def test_a_stalled_transfer_to_the_automated_reader_still_pauses() -> None:
    source = LiveSource.__new__(LiveSource)

    def stalled(_url: str) -> dict[str, object]:
        raise DownloadFailed("HTTP transfer failed; pause and retry with the same seed")

    source.chromium = stalled
    with pytest.raises(DownloadFailed, match="transfer failed"):
        source._refusing("https://draw.example/item", random.Random(0), {})


def test_a_live_429_to_the_automated_reader_is_a_refusal_not_a_pause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # On 2026-12-12 the live path turned this 429 into a 10-minute pause before W2 saw it.
    source = LiveSource(Network(tmp_path, Rules((), frozenset())), date(2026, 12, 12))
    monkeypatch.setattr(capture, "webpage", Mock(side_effect=TooManyRequests("HTTP 429")))
    source.page_view = lambda _url: _view("The bolt is grade 8 and the length is 40 mm.")
    evidence = source._refusing(CHECK.url, random.Random(0), {})
    assert evidence["chromium_status"] == 429


def test_another_quota_to_the_automated_reader_still_pauses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = LiveSource(Network(tmp_path, Rules((), frozenset())), date(2026, 12, 12))
    monkeypatch.setattr(capture, "webpage", Mock(side_effect=QuotaError("search quota")))
    source.page_view = Mock(side_effect=AssertionError("gold window opened"))
    with pytest.raises(QuotaError):
        source._refusing(CHECK.url, random.Random(0), {})


@pytest.mark.parametrize(
    "url", ["https://pornsite365.test/", "https://www.sexshop.test/", "https://m.xnxx-mirror.test/"]
)
def test_an_adult_host_is_rejected_before_any_read(url: str, tmp_path: Path) -> None:
    source = LiveSource(Network(tmp_path, Rules((), frozenset())), date(2026, 12, 12))
    with pytest.raises(Reject, match="adult site"):
        source.check(url)


def test_a_county_name_is_not_an_adult_host(tmp_path: Path) -> None:
    LiveSource(Network(tmp_path, Rules((), frozenset())), date(2026, 12, 12)).check(
        "https://www.middlesex.test/"
    )
