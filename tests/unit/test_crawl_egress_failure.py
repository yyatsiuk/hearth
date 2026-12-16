"""Expected route failures survive the daemon boundary as readable crawl results."""

import asyncio
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hearth import cli
from hearth.crawl.run import crawl_site
from hearth.egress.errors import EgressUnavailable
from hearth.models import CrawlOptions, CrawlReport, CrawlResult, Document, ScrapeOptions
from hearth.output.render import render_crawl
from tests.support.fake_engine import FakeEngine, page
from tests.support.reply_service import installed_replies


@pytest.mark.parametrize("first_page", [True, False])
async def test_page_egress_failure_is_a_failed_crawl_even_without_robots(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    first_page: bool,
) -> None:
    root = "https://example-forum.com/"
    failed = root if first_page else root + "next"

    class Reader(FakeEngine):
        async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
            if url == failed:
                raise EgressUnavailable("fixed")
            return await super().scrape(url, options)

    result = await crawl_site(
        Reader({root: page(root, links=(failed,))}),
        root,
        tmp_path / "output",
        CrawlOptions(respect_robots=False),
    )
    assert result.failure is not None
    assert result.failure.url == failed and result.done
    rendered = render_crawl(result)
    assert "Status: ERROR (egress_unavailable)" in rendered
    assert "Evidence:" in rendered and "Next step:" in rendered
    saved = CrawlResult.model_validate_json(
        (tmp_path / "output/index.json").read_text(encoding="utf-8")
    )
    assert saved == result
    report = CrawlReport(result=result)

    async def crawl_report(request: object) -> CrawlReport:
        return report

    installed_replies(monkeypatch, crawl_report=crawl_report)
    command = await asyncio.to_thread(
        CliRunner().invoke, cli.app, ["crawl", root, "-o", str(tmp_path / "cli")]
    )
    assert command.exit_code == 1 and "Next step:" in command.output
