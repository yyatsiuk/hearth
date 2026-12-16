import asyncio
import json
import time
from pathlib import Path

import httpx
from pydantic import SecretStr

from hearth.config import AdapterSettings, RedditSettings, Settings
from hearth.engine.adapters import registries
from hearth.engine.adapters.fetch import FetchContext, fetch
from hearth.engine.direct.client import DirectClient, RawResource
from hearth.models import ScrapeOptions
from tests.support.engine_defaults import SchemeGate


def test_public_registry_parsers_and_scoped_npm_names() -> None:
    assert registries.target("https://www.npmjs.com/package/@scope/name") == (
        "npm",
        "https://registry.npmjs.org/%40scope%2Fname",
    )
    npm = registries.parse(
        "https://npmjs.com/package/example",
        "npm",
        {
            "name": "example",
            "readme": "# Example\n\nA public README.",
            "dist-tags": {"latest": "1.0.0"},
        },
        ScrapeOptions(),
    )
    assert "A public README." in npm.markdown and "1.0.0" in npm.markdown
    pypi = registries.parse(
        "https://pypi.org/project/example/",
        "pypi",
        {
            "info": {
                "name": "example",
                "version": "1.0.0",
                "description": "# Example\n\nDescription",
                "description_content_type": "text/markdown",
                "project_urls": {"Documentation": "https://example.com/docs"},
            }
        },
        ScrapeOptions(),
    )
    assert "Description" in pypi.markdown and "https://example.com/docs" in pypi.links


async def test_authorization_is_not_forwarded_across_origins() -> None:
    calls = []

    async def transport(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.url.host == "example.com":
            return httpx.Response(302, headers={"location": "https://other.example.org/file"})
        return httpx.Response(200, content=b"body")

    async with DirectClient(SchemeGate(), transport=httpx.MockTransport(transport)) as direct:
        await direct.fetch(
            "https://example.com/start",
            timeout=5,
            headers={"Authorization": "Bearer fixture-token"},
        )
    assert calls[0].headers["authorization"] == "Bearer fixture-token"
    assert "authorization" not in calls[1].headers


async def test_reddit_oauth_reads_public_comments_without_persisting_secrets(tmp_path) -> None:
    payload = json.loads(await asyncio.to_thread(Path("tests/fixtures/adapters.json").read_text))[
        "reddit"
    ]
    calls = []

    async def transport(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.url.path == "/api/v1/access_token":
            assert request.method == "POST"
            assert request.headers["authorization"].startswith("Basic ")
            return httpx.Response(
                200, json={"access_token": "synthetic-bearer-secret", "token_type": "bearer"}
            )
        assert request.url.host == "oauth.reddit.com"
        assert request.headers["authorization"] == "Bearer synthetic-bearer-secret"
        # This fixture's initial listing includes a morechildren placeholder.
        if request.url.path == "/api/morechildren":
            return httpx.Response(200, json={"json": {"data": {"things": []}, "errors": []}})
        return httpx.Response(200, json=payload)

    async def browser(url: str) -> RawResource:
        raise AssertionError("OAuth never falls back to a browser token request")

    settings = Settings(
        adapters=AdapterSettings(
            reddit=RedditSettings(
                client_id="synthetic-client", client_secret=SecretStr("synthetic-client-secret")
            )
        )
    )
    async with DirectClient(SchemeGate(), transport=httpx.MockTransport(transport)) as direct:
        ctx = FetchContext(
            "https://www.reddit.com/comments/abc/title/",
            direct,
            SchemeGate(),
            browser,
            settings,
            time.monotonic() + 5,
        )
        captured = await fetch(ctx, ScrapeOptions())
    assert captured is not None and captured.parse(ScrapeOptions()).status == "ok"
    captured.save(tmp_path / "capture")
    serialized = "\n".join(p.read_text(encoding="utf-8") for p in (tmp_path / "capture").iterdir())
    assert "synthetic-bearer-secret" not in serialized
    assert "synthetic-client-secret" not in serialized
    assert all("/access_token" not in r.url for r in captured.resources)
