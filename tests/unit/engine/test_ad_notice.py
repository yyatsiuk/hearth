"""A page that answers refused ads with a notice is read again with ads, once."""

from datetime import UTC, datetime
from typing import Any

import pytest

from hearth.config import Settings
from hearth.engine import Engine
from hearth.engine.ad_notice import ad_block_notice
from hearth.engine.router import ScrapeResult
from hearth.models import Document, ScrapeOptions
from tests.support.engine_defaults import NullCache, SchemeGate


def _doc(markdown: str, *, refused: int = 3, status: str = "ok") -> Document:
    meta = {"blocked_requests": str(refused)} if refused else {}
    return Document(
        url="https://example.com/a",
        final_url="https://example.com/a",
        status=status,  # type: ignore[arg-type]
        markdown=markdown,
        meta=meta,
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


async def test_a_notice_reading_is_replaced_by_one_read_with_ads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = Engine(Settings(), cache=NullCache(), gate=SchemeGate())
    calls: list[frozenset[str]] = []

    async def attempt(*args: Any, ad_hosts: frozenset[str], **kwargs: Any) -> ScrapeResult:
        calls.append(ad_hosts)
        if ad_hosts:
            return ScrapeResult(_doc("Please allow ads on our site or subscribe."))
        return ScrapeResult(_doc("# Article\n\nThe whole article.", refused=0))

    monkeypatch.setattr(engine, "_browser_attempt", attempt)
    result = await engine._browser_scrape("https://example.com/a", ScrapeOptions(), 0.0)
    assert calls == [engine.ad_hosts, frozenset()]
    assert result.document.markdown == "# Article\n\nThe whole article."
    assert result.document.meta == {"ad_block_notice": "read again with ads"}
    await engine.close()


async def test_a_reading_without_a_notice_is_read_once(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = Engine(Settings(), cache=NullCache(), gate=SchemeGate())
    calls: list[frozenset[str]] = []

    async def attempt(*args: Any, ad_hosts: frozenset[str], **kwargs: Any) -> ScrapeResult:
        calls.append(ad_hosts)
        return ScrapeResult(_doc("# Article\n\nThe article, with its ads refused."))

    monkeypatch.setattr(engine, "_browser_attempt", attempt)
    result = await engine._browser_scrape("https://example.com/a", ScrapeOptions(), 0.0)
    assert calls == [engine.ad_hosts]
    assert result.document.meta == {"blocked_requests": "3"}
    await engine.close()
