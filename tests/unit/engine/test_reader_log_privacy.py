"""Exercise the log inputs whose provenance an AST check cannot determine."""

import logging
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from hearth.engine.adapters import arxiv, package_stats
from hearth.engine.browser import chrome
from hearth.engine.video import reader as video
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
    console = video._Log()
    with caplog.at_level(logging.DEBUG, logger=video.__name__):
        for emit in (console.debug, console.info, console.warning, console.error):
            emit("private title\nprivate filename")
    assert [(r.levelname, r.getMessage(), r.args) for r in caplog.records] == [
        ("DEBUG", "yt-dlp debug output (2 lines)", (2,)),
        ("DEBUG", "yt-dlp info output (2 lines)", (2,)),
        ("INFO", "yt-dlp warning output (2 lines)", (2,)),
        ("INFO", "yt-dlp error output (2 lines)", (2,)),
    ]
