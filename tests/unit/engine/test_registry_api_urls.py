"""A registry's own API address for a package reads as the package page does: version first.

Answers eval 2026-11-19: for "latest version of torch on PyPI" the agent scraped
https://pypi.org/pypi/torch/json, which was rendered as raw JSON; the first 30,000 of its
895,757 characters hold no version, so the agent asked `changes` next (7 of 30 runs).
"""

import json
import time
from pathlib import Path

import httpx
import pytest

from hearth.cache.store import SQLiteCache
from hearth.config import Settings
from hearth.daemon.batch import batch_scrape
from hearth.engine import Engine
from hearth.engine.adapters import registries
from hearth.engine.adapters.fetch import FetchContext, fetch
from hearth.engine.direct.client import DirectClient, RawResource
from hearth.models import ScrapeOptions
from hearth.tools.requests import BatchRowRequest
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


@pytest.mark.parametrize("name", ["demo", "@scope/demo"])
async def test_batch_query_reads_registry_manifest_fresh_and_from_cache(
    tmp_path: Path, name: str
) -> None:
    url = f"https://registry.npmjs.org/{name}/latest"
    downloads = []

    def transport(request: httpx.Request) -> httpx.Response:
        if request.url.path == f"/{name}/latest":
            downloads.append(url)
            return httpx.Response(
                200,
                json={
                    "name": name,
                    "version": "2.0.0",
                    "peerDependencies": {"widget": "^7"},
                    "engines": {"node": ">=20"},
                },
            )
        assert request.url.path in {"/-/v1/search", f"/downloads/point/last-week/{name}"}
        return httpx.Response(404)

    settings = Settings()
    request = BatchRowRequest(
        cwd=str(tmp_path),
        urls=(url,),
        query="peerDependencies engines",
        max_chars_each=2000,
        options=ScrapeOptions(fallback=False),
    )
    cache = SQLiteCache(tmp_path / "cache.db")
    async with Engine(cache=cache, gate=SchemeGate()) as engine:
        await engine.direct.close()
        engine.direct = DirectClient(engine.gate, transport=httpx.MockTransport(transport))
        for cached in (False, True):
            (doc,) = await batch_scrape(engine, request, settings)
            assert doc.ok and doc.cached is cached
            assert '"widget":"^7"' in doc.markdown and '"node":">=20"' in doc.markdown
        assert downloads == [url]
        # Older cache rows held only the formatted release card.
        summary = await cache.get(url, request.options)
        assert summary
        await cache.put(url, request.options, summary.model_copy(update={"meta": {}}))
        (upgraded,) = await batch_scrape(engine, request, settings)
        assert '"widget":"^7"' in upgraded.markdown and downloads == [url, url]
        mixed = request.model_copy(update={"urls": (url, "https://[broken")})
        good, failed = await batch_scrape(engine, mixed, settings)
        assert good.ok and failed.status == "error"


async def test_project_query_reads_arbitrary_fields_from_the_current_release(
    tmp_path: Path,
) -> None:
    url = "https://pypi.org/project/example/"
    calls = []

    def transport(request: httpx.Request) -> httpx.Response:
        if request.url.host == "pypistats.org":
            return httpx.Response(404)
        assert request.url.path == "/pypi/example/json"
        calls.append(request.url.path)
        return httpx.Response(
            200,
            json={
                "info": {
                    "name": "example",
                    "version": "2.0",
                    "summary": "Current release summary.",
                    "description": "Old summary in the README. Installation requires nothing.",
                    "requires_dist": ["widget>=2"],
                    "requires_python": ">=3.11",
                },
                "releases": {"1.0": [{"requires_python": ">=3.6"}]},
            },
        )

    request = BatchRowRequest(
        cwd=str(tmp_path),
        urls=(url,),
        query="summary",
        max_chars_each=1000,
        options=ScrapeOptions(fallback=False),
    )
    cache = SQLiteCache(tmp_path / "cache.db")
    async with Engine(cache=cache, gate=SchemeGate()) as engine:
        await engine.direct.close()
        engine.direct = DirectClient(engine.gate, transport=httpx.MockTransport(transport))
        for cached, query, required in (
            (False, "summary", "Current release summary."),
            (True, "requires_dist", "widget>=2"),
            (True, "requires_python requires_dist", "widget>=2"),
        ):
            (doc,) = await batch_scrape(
                engine, request.model_copy(update={"query": query}), Settings()
            )
            assert doc.ok and doc.cached is cached
            assert required in doc.markdown
            assert "README" not in doc.markdown and ">=3.6" not in doc.markdown
        assert len(calls) == 1
        saved = await cache.get(url, request.options)
        assert saved
        source = await cache.input_for(url, request.options, saved)
        assert source and "releases" not in json.loads(source[0])
        await cache.put(url, request.options, saved.model_copy(update={"meta": {}}))
        (refreshed,) = await batch_scrape(engine, request, Settings())
        assert "Current release summary." in refreshed.markdown and len(calls) == 2
