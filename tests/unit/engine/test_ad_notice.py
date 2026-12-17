"""A page that shows a notice instead of its text is read again with ads, once."""

from datetime import UTC, datetime
from typing import Any

import pytest

from hearth.config import Settings
from hearth.engine import Engine
from hearth.engine.browser.ad_notice import ad_block_notice
from hearth.engine.result import ScrapeResult
from hearth.models import Diagnostics, Document, ScrapeOptions
from tests.support.engine_defaults import NullCache, SchemeGate


def _doc(markdown: str, *, refused: int = 3, status: str = "ok", thin: bool = True) -> Document:
    meta = {"blocked_requests": str(refused)} if refused else {}
    return Document(
        url="https://example.com/a",
        final_url="https://example.com/a",
        status=status,  # type: ignore[arg-type]
        markdown=markdown,
        meta=meta,
        diagnostics=Diagnostics(warnings=("thin_content",) if thin else ()),
        fetched_at=datetime.now(UTC),
    )


@pytest.mark.parametrize(
    "text",
    [
        "## Please allow ads on this site\n\nIt seems you use an ad blocker.",
        "It looks like you are using an ad-blocker. Our writers are paid by ads.",
        "Please consider disabling your adblocker for this site.",
        "Turn off your ad blocker and reload to keep reading.",
        "Ad blockers prevent us from showing you this recipe.",
        "Support our free content by allowing ads.",
    ],
)
def test_notices_that_ask_for_ads_are_recognised(text: str) -> None:
    assert ad_block_notice(_doc("# Recipe\n\n" + text)) is not None


@pytest.mark.parametrize(
    "text",
    [
        "The publisher sells ads on the sidebar and in the newsletter.",
        "Browsers ship tracking protection; extensions block more.",
        "We measured blockers in the queue: the ad server answered in 40 ms.",
    ],
)
def test_ordinary_text_about_ads_is_not_a_notice(text: str) -> None:
    assert ad_block_notice(_doc(text)) is None


def test_only_an_ok_reading_that_refused_requests_can_hold_a_notice() -> None:
    notice = "Please turn off your ad blocker."
    assert ad_block_notice(_doc(notice, refused=0)) is None
    assert ad_block_notice(_doc(notice, status="blocked")) is None


def test_a_notice_over_hidden_text_is_still_a_notice() -> None:
    # The page hid its text behind the notice: reading it with ads shows the page itself.
    text = "Please turn off your ad blocker.\n\n" + "The whole biography. " * 40
    hidden = _doc(text, thin=False).model_copy(
        update={"diagnostics": Diagnostics(warnings=("hidden_text",))}
    )
    assert ad_block_notice(hidden) is not None


def test_a_reading_with_its_text_beside_the_notice_stands() -> None:
    # Three of the four pages that showed a notice kept all their text (ad_notice.py).
    article = "# Character\n\n" + "The whole biography. " * 40
    whole = _doc(article + "\n\nAd blockers prevent us from providing you this.", thin=False)
    assert ad_block_notice(whole) is None


async def test_a_notice_reading_is_replaced_by_one_read_with_ads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = Engine(Settings(), cache=NullCache(), gate=SchemeGate())
    calls: list[frozenset[str]] = []

    async def attempt(*args: Any, ad_hosts: frozenset[str], **kwargs: Any) -> ScrapeResult:
        calls.append(ad_hosts)
        if ad_hosts:
            return ScrapeResult(_doc("Please allow ads on our site or subscribe."))
        return ScrapeResult(_doc("# Article\n\nThe whole article.", refused=0, thin=False))

    monkeypatch.setattr(engine.browser_reader, "_attempt", attempt)
    result = await engine.browser_reader.read("https://example.com/a", ScrapeOptions(), 0.0)
    assert calls == [engine.browser_reader.ad_hosts, frozenset()]
    assert result.document.markdown == "# Article\n\nThe whole article."
    assert result.document.meta == {"ad_block_notice": "read again with ads"}
    await engine.close()


async def test_a_reading_without_a_notice_is_read_once(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = Engine(Settings(), cache=NullCache(), gate=SchemeGate())
    calls: list[frozenset[str]] = []

    async def attempt(*args: Any, ad_hosts: frozenset[str], **kwargs: Any) -> ScrapeResult:
        calls.append(ad_hosts)
        return ScrapeResult(_doc("# Article\n\nThe article, with its ads refused.", thin=False))

    monkeypatch.setattr(engine.browser_reader, "_attempt", attempt)
    result = await engine.browser_reader.read("https://example.com/a", ScrapeOptions(), 0.0)
    assert calls == [engine.browser_reader.ad_hosts]
    assert result.document.meta == {"blocked_requests": "3"}
    await engine.close()
