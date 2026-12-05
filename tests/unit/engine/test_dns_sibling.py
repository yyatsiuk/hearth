"""A name that does not resolve: the next step names the sibling host (docs/DESIGN.md 5).

On 2026-11-26 `www.lni.wa.gov` failed to resolve twice while `lni.wa.gov` read. hearth does
not try another host by itself; the reply says which one is worth one try.
"""

import pytest

from hearth.config import Settings
from hearth.models import ScrapeOptions
from hearth.output.render import render_document
from tests.support.engine_defaults import NullCache, SchemeGate
from tests.support.public_ladder import ScriptedPublicEngine


@pytest.mark.parametrize(
    ("url", "sibling"),
    [
        (
            "https://www.example-forum.com/claims/status?id=7",
            "https://example-forum.com/claims/status?id=7",
        ),
        ("https://example-forum.com/claims", "https://www.example-forum.com/claims"),
        ("http://www.agency.example-forum.gov/", "http://agency.example-forum.gov/"),
    ],
)
async def test_the_next_step_names_the_address_with_or_without_www(url: str, sibling: str) -> None:
    calls: list[str] = []

    class Unresolved(ScriptedPublicEngine):
        async def read_public(self, url, options, deadline, retry_on_block):  # type: ignore[no-untyped-def]
            calls.append(url)
            raise RuntimeError(f"Page.goto: net::ERR_NAME_NOT_RESOLVED at {url}")

    async with Unresolved(Settings(), cache=NullCache(), gate=SchemeGate(), passes=None) as engine:
        doc = await engine.scrape(url, ScrapeOptions())
    assert len(calls) == 1  # no other host is asked
    assert doc.status == "error" and doc.block and doc.block.kind == "dns"
    step = doc.block.suggestion
    assert "did not resolve" in step and f"`{sibling}`" in step and "one try" in step
    assert sibling in render_document(doc)


@pytest.mark.parametrize("url", ["https://intranet/page", "https://192.0.2.10/page"])
async def test_no_sibling_for_a_bare_name_or_an_address(url: str) -> None:
    class Unresolved(ScriptedPublicEngine):
        async def read_public(self, url, options, deadline, retry_on_block):  # type: ignore[no-untyped-def]
            raise RuntimeError(f"net::ERR_NAME_NOT_RESOLVED at {url}")

    async with Unresolved(Settings(), cache=NullCache(), gate=SchemeGate(), passes=None) as engine:
        doc = await engine.scrape(url, ScrapeOptions())
    assert doc.block and doc.block.kind == "dns"
    assert "www." not in doc.block.suggestion and "did not resolve" in doc.block.suggestion
