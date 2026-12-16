"""A real Chrome read with the priced-offer kinds absent: their page hooks are simply not there."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.browser
ROOT = Path(__file__).resolve().parents[2]

_READ = """
import tests.support.without_offers  # noqa: F401 - first, before any hearth import
import asyncio, json, sys

from hearth import registry
from hearth.engine import Engine
from hearth.models import ScrapeOptions


async def read(url):
    async with Engine() as engine:
        return await engine.scrape_with_artifact(url, ScrapeOptions(browser_http=False))


result = asyncio.run(read(sys.argv[1]))
document = result.document
print(json.dumps({
    "present": registry.present(),
    "status": document.status,
    "tier": document.tier,
    "rendered": result.snapshot is not None and result.snapshot.root.rect is not None,
    "markdown": document.markdown,
    "offer_modules": sorted(name for name in sys.modules if registry.offer_module(name)),
}))
"""


def test_a_fixture_page_reads_in_chrome_without_the_offer_kinds(fixture_server: str) -> None:
    done = subprocess.run(
        [sys.executable, "-c", _READ, fixture_server + "/article"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
        encoding="utf-8",
    )
    assert done.returncode == 0, done.stderr
    seen = json.loads(done.stdout.strip().splitlines()[-1])
    assert seen["present"] is False and seen["offer_modules"] == []
    assert (seen["status"], seen["tier"], seen["rendered"]) == ("ok", "browser", True)
    assert "| alpha | 42 |" in seen["markdown"]
