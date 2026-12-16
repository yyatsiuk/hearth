"""The draw cache's keys are pinned: the pilot's pre-warmed cache must keep replaying.

The pilot cache was captured on 2026-12-07 and the pilot draw replays it on 2026-12-10. A change
to how a GET, a rendered page or a downloaded file is keyed would silently turn every cached
reply into a live request, so these digests are the values the cache uses today.
"""

import json
from collections.abc import Callable
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from evals.capability import capture, network
from evals.capability.network import Network, Page, Rules
from evals.capability.pools import data_file

from tests.unit.test_capability_stop_replies import Handler, Server

PAGE = "https://pin.example/docs/page"
API = "https://pin.example/api/records"
PDF = "https://pin.example/files/report.pdf"
CSV = "https://pin.example/files/table.csv"
PAGE_KEY = "fe6b13f434dda66edba9011321cef46fb133e0a76ffd4a422e1ce7852e5faa01"
API_JSON_KEY = "6c9c37f7b2f4b48b20bb44d0c45f363308de1ed553c3fa0c8ec3dccbfcc5dd3c"
PDF_KEY = "f61762628d833ee9f1f82be0f47d0513db6f11c5c5a89d2063a8751ae53f23af"
CSV_KEY = "bf558b260859e03816393fbce32c496f483cee77a1f83f053c6254fa5a616121"


@pytest.fixture
def serve(monkeypatch: pytest.MonkeyPatch) -> Callable[[Handler], Server]:
    def install(handler: Handler) -> Server:
        server = Server(handler)
        monkeypatch.setattr(network.subprocess, "run", server)
        monkeypatch.setattr(network.time, "sleep", lambda _s: None)
        monkeypatch.setattr(
            network.socket, "getaddrinfo", lambda *a, **k: [(0, 0, 0, "", ("93.184.215.14", 443))]
        )
        return server

    return install


def _reply(url: str, _n: int) -> tuple[int, dict[str, str], bytes]:
    if url == API:
        return 200, {"content-type": "application/json"}, b"[]"
    if url == PDF:
        return 200, {"content-type": "application/pdf"}, b"%PDF-1.7 invented"
    return 200, {"content-type": "text/html"}, b"<html><body>invented</body></html>"


def test_a_get_and_a_downloaded_file_keep_their_cache_keys(
    tmp_path: Path, serve: Callable[[Handler], Server]
) -> None:
    server = serve(_reply)
    net = Network(tmp_path, Rules((), frozenset()))
    for _ in range(2):  # the second round must replay every key from the cache
        net.get(PAGE)
        net.get(PAGE, browser_ua=True)
        net.get(API, expect_json=True)
        data_file(net, CSV, False)
        net.pdf(PDF, False)
    assert len(server.urls) == 5
    assert (tmp_path / "http" / PAGE_KEY).is_file()
    assert (tmp_path / "http" / (PAGE_KEY + ".json")).is_file()
    assert (tmp_path / "browser-ua-http" / PAGE_KEY).is_file()
    assert (tmp_path / "http" / API_JSON_KEY).is_file()
    assert (tmp_path / "http" / CSV_KEY).is_file()
    assert (tmp_path / "pdf" / PDF_KEY).read_bytes() == b"%PDF-1.7 invented"


@pytest.mark.parametrize("folder", ["rendered", "browser-ua-rendered"])
def test_a_rendered_page_keeps_its_cache_key(
    tmp_path: Path, serve: Callable[[Handler], Server], folder: str
) -> None:
    # A cached render replays without Chromium or a request; the manifest's name is the key.
    server = serve(_reply)
    snap = {"url": PAGE, "status": 200, "title": "Invented", "text": "invented", "plain": ""}
    manifest = tmp_path / folder / (PAGE_KEY + ".json")
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps(snap), encoding="utf-8")
    net = Network(tmp_path, Rules((), frozenset()))
    comparison = Page(PAGE, 200, {}, b"") if folder == "browser-ua-rendered" else None
    assert capture.webpage(net, PAGE, comparison=comparison) == snap
    assert server.urls == []


@pytest.mark.parametrize("folder", ["rendered", "browser-ua-rendered"])
def test_a_stored_429_render_is_never_replayed(
    tmp_path: Path,
    serve: Callable[[Handler], Server],
    monkeypatch: pytest.MonkeyPatch,
    folder: str,
) -> None:
    # Every resume of the scored draw replayed one page's stored 429 render without a request,
    # so waiting could never help (2026-12-07). The page is rendered again under the same key.
    serve(_reply)
    manifest = tmp_path / folder / (PAGE_KEY + ".json")
    manifest.parent.mkdir(parents=True)
    limited = {"url": PAGE, "status": 429, "title": "Too Many Requests", "text": "", "plain": ""}
    manifest.write_text(json.dumps(limited), encoding="utf-8")
    renders: list[str] = []

    async def render(
        net: Network, url: str, initial: Page, path: Path, proxy: str, fetched: datetime
    ) -> dict[str, Any]:
        renders.append(path.name)
        snap = {"url": url, "status": 200, "title": "Invented", "text": "invented", "plain": ""}
        path.with_suffix(".json").write_text(json.dumps(snap), encoding="utf-8")
        return snap

    monkeypatch.setattr(capture, "_render", render)
    monkeypatch.setattr(capture, "browser_proxy", lambda _rules: nullcontext("http://127.0.0.1:9"))
    net = Network(tmp_path, Rules((), frozenset()))
    comparison = Page(PAGE, 200, {}, b"") if folder == "browser-ua-rendered" else None
    for _ in range(2):  # the second read replays the new render
        assert capture.webpage(net, PAGE, comparison=comparison)["status"] == 200
    assert renders == [PAGE_KEY]
