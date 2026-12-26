"""Exercise the log inputs whose provenance an AST check cannot determine."""

import json
import logging
import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from playwright.async_api import Error

from hearth.engine.adapters import arxiv, package_stats, rxiv
from hearth.engine.browser import chrome, diagrams
from hearth.engine.pdf import ocr
from hearth.engine.pdf.source import Raster
from hearth.engine.video import reader as video
from hearth.engine.video import worker as video_worker
from hearth.models import ScrapeOptions
from tests.support.engine_defaults import SchemeGate
from tests.unit.engine.test_arxiv import _raw
from tests.unit.engine.test_preprint_metadata import _atom


def test_arxiv_unavailable_record_omits_identifier(caplog: pytest.LogCaptureFixture) -> None:
    item = arxiv.Paper("2401.01234", "v2")
    resources = [
        _raw(item.metadata_url, _atom(2)),
        _raw(arxiv.Paper(item.identifier).metadata_url, b"invalid XML"),
    ]
    with caplog.at_level(logging.INFO, logger=arxiv.__name__):
        arxiv.parse("https://arxiv.org/abs/2401.01234v2", resources, ScrapeOptions())
    record = next(r for r in caplog.records if r.getMessage().startswith("arXiv latest-version"))
    assert (record.getMessage(), record.args) == ("arXiv latest-version record unavailable", ())


def test_chrome_bundle_error_omits_path(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    bundle = tmp_path / "private-name.app"
    (bundle / "Contents").mkdir(parents=True)
    (bundle / "Contents/Info.plist").write_bytes(b"malformed plist")
    with caplog.at_level(logging.DEBUG, logger=chrome.__name__):
        assert chrome.chrome_executable(bundle) is None
    record = caplog.records[-1]
    assert record.getMessage() == "Cannot read Chrome bundle metadata: InvalidFileException"
    assert record.args == ("InvalidFileException",)


def test_invalid_weekly_count_omits_provider_name(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger=package_stats.__name__):
        assert (
            package_stats.npm_week((_raw("https://api.npmjs.org/count", b"{}"),), "private package")
            is None
        )
    record = caplog.records[-1]
    assert (record.getMessage(), record.args) == ("Invalid npm weekly download count", ())


async def test_package_statistics_omits_search_text(caplog: pytest.LogCaptureFixture) -> None:
    ctx = MagicMock(gate=SchemeGate(), fetch=AsyncMock(side_effect=ValueError("provider text")))
    with caplog.at_level(logging.INFO, logger=package_stats.__name__):
        await package_stats.companion(ctx, "npm", "https://registry.example/private-query")
    record = caplog.records[-1]
    assert record.getMessage() == "Package statistics unavailable for npm: ValueError"
    assert record.args == ("npm", "ValueError")


def test_downloader_console_keeps_levels_and_counts(caplog: pytest.LogCaptureFixture) -> None:
    console = video_worker._Log()
    with caplog.at_level(logging.DEBUG, logger=video_worker.__name__):
        for emit in (console.debug, console.info, console.warning, console.error):
            emit("private title\nprivate filename")
    assert [(r.levelname, r.getMessage(), r.args) for r in caplog.records] == [
        ("DEBUG", "yt-dlp debug output (2 lines)", (2,)),
        ("DEBUG", "yt-dlp info output (2 lines)", (2,)),
        ("INFO", "yt-dlp warning output (2 lines)", (2,)),
        ("INFO", "yt-dlp error output (2 lines, login_required)", (2, "login_required")),
    ]


async def test_npm_download_period_omits_package_identifier(
    caplog: pytest.LogCaptureFixture,
) -> None:
    ctx = MagicMock(fetch=AsyncMock(side_effect=ValueError("private failure")))
    ctx.companion_budget.return_value = nullcontext()
    with caplog.at_level(logging.INFO, logger=package_stats.__name__):
        await package_stats.npm_downloads(ctx, "https://registry.example/owner-lookup")
    assert caplog.records[-1].getMessage() == "npm download period unavailable: ValueError"


def test_rxiv_publication_omits_record_identifier(caplog: pytest.LogCaptureFixture) -> None:
    item = rxiv.Record("medrxiv", "10.1101/fixture-lookup", "v1")
    with caplog.at_level(logging.INFO, logger=rxiv.__name__):
        rxiv._publication(item, b"{}", ScrapeOptions())
    assert caplog.records[-1].getMessage() == "No usable publication record for medrxiv"


@pytest.mark.parametrize(
    ("detail", "label"),
    [
        pytest.param(
            "Page.goto: Timeout 30000ms exceeded.\n"
            '  - navigating to "https://x.test/net::ERR_CONNECTION_RESET"',
            "Error",
            id="call-log-url",
        ),
        pytest.param(
            "Page.goto: net::ERR_NAME_NOT_RESOLVED at https://x.test/net::ERR_CONNECTION_RESET",
            "Error net::ERR_NAME_NOT_RESOLVED",
            id="code-before-url",
        ),
        pytest.param(
            "Page.goto: navigation failed at https://x.test/net::ERR_CONNECTION_RESET",
            "Error",
            id="code-only-in-url",
        ),
        pytest.param(
            "Page.goto: net::ERR_NAME_NOT_RESOLVED at https://x.test/",
            "Error net::ERR_NAME_NOT_RESOLVED",
            id="prefixed-code",
        ),
        pytest.param(
            "net::ERR_CONNECTION_RESET", "Error net::ERR_CONNECTION_RESET", id="bare-code"
        ),
        pytest.param("Page.goto: net::ERR_CONNECTION_RESET in text", "Error", id="wrong-suffix"),
        pytest.param(
            "Page.goto: net::ERR_PRIVATE_LOOKUP at https://x.test/net::ERR_CONNECTION_RESET",
            "Error",
            id="unknown-code-before-url",
        ),
        (
            "net::ERR_NAME_NOT_RESOLVED at https://docs.example/private",
            "Error net::ERR_NAME_NOT_RESOLVED",
        ),
        ("failed: net::ERR_CONNECTION_RESET\nprivate data", "Error net::ERR_CONNECTION_RESET"),
        ("cookie net::ERR_PRIVATE_LOOKUP at /private", "Error"),
        ("net::ERR_CONNECTION_RESETprivate", "Error"),
        ("no token /private/file", "Error"),
    ],
)
async def test_playwright_diagnostic_keeps_only_network_code(
    caplog: pytest.LogCaptureFixture, detail: str, label: str
) -> None:
    session = MagicMock(send=AsyncMock(side_effect=Error(detail)), detach=AsyncMock())
    page = MagicMock()
    page.context.new_cdp_session = AsyncMock(return_value=session)
    with caplog.at_level(logging.DEBUG, logger=diagrams.__name__):
        await diagrams.svg_labels(page, "https://docs.example/", 5)
    assert caplog.records[-1].getMessage() == f"Diagram labels unavailable ({label})"


@pytest.mark.parametrize(("exit_status", "kind"), [(0, "rate_limited"), (17, ""), (124, "")])
async def test_video_worker_reports_classified_failure_or_exit(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, exit_status: int, kind: str
) -> None:
    url = "https://video.example/private-id"
    message = "ERROR: 429 at private address"
    doc = video.failure(url, message)
    monkeypatch.setattr(
        video,
        "worker_output",
        AsyncMock(return_value=(exit_status, json.dumps({"error": message}).encode())),
    )
    with caplog.at_level(logging.INFO, logger=video.__name__):
        if exit_status:
            with pytest.raises(TimeoutError if exit_status == 124 else ValueError):
                await video._extract_document(url, 1)
        else:
            result = await video._extract_document(url, 1)
            assert result.model_copy(update={"fetched_at": doc.fetched_at}) == doc
    assert [r.getMessage() for r in caplog.records] == [
        f"yt-dlp worker exited with status {exit_status}"
        if exit_status
        else f"yt-dlp read failed: {kind}"
    ]


def test_refused_ocr_page_reports_dimensions_only(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def refuse(raster: Raster) -> None:
        raise ocr.OcrFailed("private recognised text")

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(ocr, "_vision", refuse)
    assert ocr.recognise(Raster(bytes(12), 4, 3, 4, 1.0), 1) == ()
    assert caplog.records[-1].getMessage() == "OCR refused a 4 x 3 pixel page: OcrFailed"
    with pytest.raises(ocr.OcrFailed):
        ocr.recognise(Raster(bytes(12), 4, 3, 4, 1.0), 1, strict=True)


def test_ocr_sample_reports_worker_exit_without_output(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    run = subprocess.CompletedProcess(
        ["ocr"], 19, stdout="private recognised text", stderr="private file"
    )
    monkeypatch.setattr(ocr.subprocess, "run", lambda *a, **kw: run)
    assert ocr.sample_check(1)[0] is None
    assert [r.getMessage() for r in caplog.records if "19" in r.getMessage()] == [
        "OCR sample worker exited with status 19"
    ]
    assert "private" not in caplog.text


async def test_video_worker_rejects_an_unknown_failure_label(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    url = "https://video.example/private-id"
    # The child sends no label at all: one that tries to is refused, its text unquoted.
    reply = {"error": "provider message", "kind": "private lookup"}
    send = AsyncMock(return_value=(0, json.dumps(reply).encode()))
    monkeypatch.setattr(video, "worker_output", send)
    with pytest.raises(ValueError, match="unreadable reply") as refused:
        await video._extract_document(url, 1)
    assert "private" not in str(refused.value)
    send.return_value = (0, json.dumps({"error": "hidden lookup"}).encode())
    with caplog.at_level(logging.INFO, logger=video.__name__):
        result = await video._extract_document(url, 1)
    assert result.block is not None and result.block.kind == "video_error"
    assert caplog.records[-1].getMessage() == "yt-dlp read failed: video_error"
