"""W1's refused sitemaps and page links are kept for the whole draw, so a resume replays them."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from evals.capability.network import DownloadFailed, Network, Reject, Rules
from evals.capability.pools import LiveSource
from evals.capability.shops_b3 import PageView


def _source(root: Path) -> LiveSource:
    return LiveSource(Network(root, Rules((), frozenset())), date(2026, 12, 12))


def test_a_stalled_sitemap_is_refused_at_once_after_a_resume(tmp_path: Path) -> None:
    calls: list[str] = []

    def stalled(url: str, **_kwargs: object) -> None:
        calls.append(url)
        raise DownloadFailed("HTTP transfer failed")

    first = _source(tmp_path)
    first.net.get = stalled  # type: ignore[method-assign]
    with pytest.raises(DownloadFailed):
        first._sitemap("https://shop.example/sitemap.xml")
    resumed = _source(tmp_path)
    resumed.net.get = stalled  # type: ignore[method-assign]
    with pytest.raises(Reject, match="product sitemap refused"):
        resumed._sitemap("https://shop.example/sitemap.xml")
    assert calls == ["https://shop.example/sitemap.xml"]


def test_home_page_links_and_checks_are_read_once_per_draw(tmp_path: Path) -> None:
    reads: list[str] = []

    def view(url: str) -> PageView:
        reads.append(url)
        checked = "blocked" in url
        return PageView(
            url,
            "t",
            (),
            None,
            None,
            links=("https://shop.example/p/1",),
            visitor_check=checked,
        )

    for _ in range(2):
        source = _source(tmp_path)
        source.page_view = view
        assert source._category_links("shop.example") == ["https://shop.example/p/1"]
        with pytest.raises(Reject, match="visitor check"):
            source._category_links("blocked.example")
    assert reads == ["https://shop.example/", "https://blocked.example/"]
