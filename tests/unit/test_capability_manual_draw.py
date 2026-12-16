"""Manual observations and unattended draw accounting on invented inputs."""

import json
import sys
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from random import Random
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from evals.capability import capture, capture_manual, sample, trial
from evals.capability.network import (
    DownloadFailed,
    Network,
    Page,
    PoolError,
    QuotaError,
    Reject,
    Rules,
)
from evals.capability.pools import LiveSource
from evals.capability.pools_index import Candidate
from playwright.async_api import TimeoutError

SITE = "https://draw.example"
DIAGNOSTIC = "render failed: TimeoutError: Page.goto: Timeout 60000ms exceeded."


def test_render_diagnostic_reaches_pending_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cause = TimeoutError("Page.goto: Timeout 60000ms exceeded.\nCall log: private details")
    pw = MagicMock()
    browser = AsyncMock()
    browser.new_browser_cdp_session.return_value.on = Mock()
    browser.new_context.return_value.new_page.return_value.goto.side_effect = cause
    pw.return_value.__aenter__.return_value.chromium.launch = AsyncMock(return_value=browser)
    monkeypatch.setattr(capture, "async_playwright", pw)
    net = Network(tmp_path, Rules((), frozenset()))
    initial = Page(SITE, 200, {}, b"<p>fixture</p>")
    with pytest.raises(PoolError) as caught:
        capture.webpage(net, SITE, comparison=initial)
    assert str(caught.value) == DIAGNOSTIC
    with pytest.raises(PoolError, match="ordinary logged-out observation"):
        LiveSource(net, date(2030, 1, 1))._snap(SITE, False, comparison=initial)
    pending = next((tmp_path / "manual").glob("*.pending.json"))
    assert json.loads(pending.read_bytes())["reason"] == DIAGNOSTIC


@pytest.mark.parametrize("command", ["sample", "trial"])
def test_no_manual_cli_logs_reason_and_continues(
    command: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    refused, valid = SITE + "/first", SITE + "/second"

    def stream(self: LiveSource, family: str, rng: Random) -> Iterator[Candidate]:
        return iter(
            [Candidate(valid)] if family == "second" else [Candidate(refused), Candidate(valid)]
        )

    def render(net: Network, url: str, **kwargs: Any) -> dict[str, Any]:
        if url == refused:
            raise PoolError(DIAGNOSTIC)
        return {
            "url": url,
            "text": "An invented answer",
            "plain": "",
            "title": "Fixture",
            "heading": "",
            "status": 200,
        }

    monkeypatch.setattr(LiveSource, "stream", stream)
    monkeypatch.setattr(
        Network, "get", lambda self, url, **kwargs: Page(url, 200, {}, b"<p>fixture</p>")
    )
    monkeypatch.setattr(capture, "webpage", render)
    args = [command, "--no-manual", "--as-of", "2030-01-01T00:00:00Z", "--private", str(tmp_path)]
    panels = tmp_path / "evals" / "panels"
    panels.mkdir(parents=True)
    (panels / "sources.json").write_text("[]", encoding="utf-8")
    args += ["--private-evals", str(panels.parent)]
    expected = "manual observation unavailable: " + DIAGNOSTIC
    if command == "sample":
        args += ["--seed", "pilot", "--runtime", "unused", "--out", str(tmp_path / "out")]
        monkeypatch.setattr(sample, "PILOT", {"C1": ("docs",)})
        monkeypatch.setattr(
            sample, "write_task", lambda row, n, url, *a, **kw: {"id": "C1-01", "url": url}
        )
        monkeypatch.setattr(sys, "argv", args)
        sample.main()
        events = (tmp_path / "out/draw.jsonl").read_text(encoding="utf-8").splitlines()
        assert json.loads(capsys.readouterr().out)["manual_unavailable_by_row"] == {"C1": 1}
    else:
        monkeypatch.setattr(trial, "SOURCES", {"C1": ("first",), "A2": ("second",)})
        monkeypatch.setattr(sys, "argv", args)
        with pytest.raises(SystemExit, match="trial incomplete"):
            trial.main()
        events = (tmp_path / "trial-journal.jsonl").read_text(encoding="utf-8").splitlines()
        assert json.loads(capsys.readouterr().out)["manual_unavailable_by_row"] == {
            "C1": 1,
            "A2": 0,
        }
    rejected, accepted = map(json.loads, events)
    assert (rejected["decision"], rejected["reason"]) == ("rejected", expected)
    assert accepted["url"] == valid and accepted["decision"] in {"kept", "captured"}
    assert not (tmp_path / "manual").exists()


def test_unattended_public_render_reason_omits_echoed_url(tmp_path: Path) -> None:
    detail = "render failed: Error: Page.goto: net::ERR_HTTP2_PROTOCOL_ERROR at https://private.example/details"
    with pytest.raises(Reject) as error:
        capture_manual.observe(tmp_path, SITE, False, no_manual=True, reason=detail)
    assert (
        str(error.value) == "manual observation unavailable: render failed: Error: Page.goto: "
        "net::ERR_HTTP2_PROTOCOL_ERROR"
    )


def test_unattended_draw_pauses_on_a_rendered_429_as_the_candidates_failed_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A quota pause is never counted, so a page that kept answering 429 halted the draw.
    source = LiveSource(Network(tmp_path, Rules((), frozenset())), date(2030, 1, 1), no_manual=True)
    monkeypatch.setattr(capture, "webpage", lambda *args, **kw: {"status": 429})
    with pytest.raises(DownloadFailed, match="HTTP 429") as caught:
        source._snap(SITE, False)
    assert not isinstance(caught.value, QuotaError)


def test_unattended_block_a_document_with_wall_marker_refills(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    net = Network(tmp_path, Rules((), frozenset()))
    source = LiveSource(net, date(2030, 1, 1), no_manual=True)
    first, second = SITE + "/one", SITE + "/two"
    monkeypatch.setattr(source, "stream", lambda *_: iter(map(Candidate, (first, second))))
    monkeypatch.setattr(net, "get", lambda url, **kw: Page(url, 200, {}, b"%PDF-" + url.encode()))
    monkeypatch.setattr(
        capture,
        "pdf_text",
        lambda data: ["sign in to read" if data.endswith(b"one") else "An invented fact"],
    )
    events = []
    sample.draw(
        "fixture",
        {"A2": ("shared",)},
        source,
        lambda row, n, url, *a: {"id": "A2-01", "url": url},
        events.append,
    )
    assert [
        (e["decision"], e["url"] if e["decision"] == "kept" else e["reason"]) for e in events
    ] == [
        ("rejected", "manual observation unavailable: possible wall in document text"),
        ("kept", second),
    ]
