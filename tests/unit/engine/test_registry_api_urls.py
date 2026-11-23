"""A registry's own API address for a package reads as the package page does: version first.

Answers eval 2026-11-19: for "latest version of torch on PyPI" the agent scraped
https://pypi.org/pypi/torch/json, which was rendered as raw JSON; the first 30,000 of its
895,757 characters hold no version, so the agent asked `changes` next (7 of 30 runs).
"""

import json
import time

import httpx
import pytest

from hearth.config import Settings
from hearth.engine.adapters import registries
from hearth.engine.adapters.fetch import FetchContext, fetch
from hearth.engine.direct import DirectClient, RawResource
from hearth.models import ScrapeOptions
from tests.support.engine_defaults import SchemeGate


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://pypi.org/pypi/torch/json", ("pypi", "https://pypi.org/pypi/torch/json")),
        (
            "https://pypi.org/pypi/Typing_Extensions/json/",
            ("pypi", "https://pypi.org/pypi/Typing_Extensions/json"),
        ),
        ("https://registry.npmjs.org/axios", ("npm", "https://registry.npmjs.org/axios")),
        ("https://registry.npmjs.org/axios/latest", ("npm", "https://registry.npmjs.org/axios")),
        (
            "https://registry.npmjs.org/@scope/name",
            ("npm", "https://registry.npmjs.org/%40scope%2Fname"),
        ),
        (
            "https://registry.npmjs.org/@scope%2Fname",
            ("npm", "https://registry.npmjs.org/%40scope%2Fname"),
        ),
    ],
)
def test_a_registry_api_address_of_a_package_takes_the_registry_adapter(
    url: str, expected: tuple[str, str]
) -> None:
    assert registries.target(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        # One version's metadata (library sync reads these) stays as it is.
        "https://pypi.org/pypi/torch/2.15.0/json",
        "https://registry.npmjs.org/react/19.0.0",
        "https://registry.npmjs.org/-/v1/search?text=react",
        "https://registry.npmjs.org/",
        "https://pypi.org/simple/torch/",
    ],
)
def test_other_registry_api_addresses_are_read_as_they_are(url: str) -> None:
    assert registries.target(url) is None


async def test_a_pypi_document_larger_than_the_page_cap_is_still_read() -> None:
    # 2026-11-20: aiohttp's JSON document is 9,472,099 bytes (every file of every release),
    # over the direct reader's 5 MB cap for JSON, so its project page fell to the browser
    # and its API address failed outright.
    releases = {f"1.{i}.0": [{"filename": "x" * 900}] * 10 for i in range(700)}
    payload = {
        "info": {"name": "bigpkg", "version": "3.14.5", "description": "Big package."},
        "releases": releases,
    }
    body = json.dumps(payload).encode()
    assert len(body) > 5 * 1024 * 1024

    async def transport(request: httpx.Request) -> httpx.Response:
        if request.url.host == "pypistats.org":
            assert request.url.path == "/api/packages/bigpkg/recent"
            return httpx.Response(404)
        assert request.url.path == "/pypi/bigpkg/json"
        return httpx.Response(200, content=body, headers={"content-type": "application/json"})

    async def browser(url: str) -> RawResource:
        raise AssertionError("the registry API answers")

    async with DirectClient(SchemeGate(), transport=httpx.MockTransport(transport)) as direct:
        ctx = FetchContext(
            "https://pypi.org/pypi/bigpkg/json",
            direct,
            SchemeGate(),
            browser,
            Settings(),
            time.monotonic() + 10,
        )
        captured = await fetch(ctx, ScrapeOptions())
    assert captured is not None
    document = captured.parse(ScrapeOptions())
    assert document.status == "ok" and "Latest version: 3.14.5" in document.markdown
