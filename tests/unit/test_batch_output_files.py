import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest

import hearth.daemon.app as app_module
from hearth.config import HostPolicy, PolicySettings, Settings
from hearth.models import Document, ScrapeOptions
from hearth.output.render import render_document
from tests.support.fake_engine import FakeEngine, page
from tests.support.platform import needs_symlinks


@asynccontextmanager
async def service_client(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, engine: FakeEngine, settings: Settings
) -> AsyncIterator[httpx.AsyncClient]:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path / "runtime"))
    monkeypatch.setattr(app_module, "create_engine", lambda *args, **kwargs: engine)
    monkeypatch.setattr(app_module, "configure_logging", lambda *args: logging.getLogger("test"))
    service = app_module.Service(settings)
    monkeypatch.setattr(app_module, "Service", lambda _: service)
    app = app_module.create_app(settings, lambda: None)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://hearth"
        ) as client:
            yield client
    finally:
        await service.close()


async def test_batch_claims_directory_before_scraping(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "index.json").write_text('{"job_id":"old"}', encoding="utf-8")
    engine = FakeEngine({"https://example.com/": page("https://example.com/")})
    settings = Settings(policy_defaults=PolicySettings(allow_private_hosts=True))
    async with service_client(monkeypatch, tmp_path, engine, settings) as client:
        response = await client.post(
            "/v1/batch",
            json={"cwd": str(tmp_path), "urls": ["https://example.com/"], "out_dir": str(tmp_path)},
        )
        assert response.status_code == 400
        assert "index.json" in response.text and "overwrite" in response.text
        assert not engine.visited and not (tmp_path / "001-index.md").exists()


@needs_symlinks
@pytest.mark.parametrize("symlink", [False, True])
async def test_batch_never_overwrites_unowned_markdown_index(
    symlink: bool,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    target = tmp_path / ".sensitive" if symlink else tmp_path / "index.md"
    target.write_text("preserve user content", encoding="utf-8")
    if symlink:
        (tmp_path / "index.md").symlink_to(target)
    engine = FakeEngine({"https://example.com/": page("https://example.com/")})
    settings = Settings(policy_defaults=PolicySettings(allow_private_hosts=True))
    async with service_client(monkeypatch, tmp_path, engine, settings) as client:
        response = await client.post(
            "/v1/batch",
            json={
                "cwd": str(tmp_path),
                "source": "mcp",
                "urls": ["https://example.com/"],
                "out_dir": str(tmp_path),
            },
        )
        assert response.status_code == 400
        assert not engine.visited and target.read_text(encoding="utf-8") == "preserve user content"


@needs_symlinks
async def test_batch_generated_page_cannot_follow_dangling_hidden_symlink(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    target = tmp_path / ".sensitive"
    (tmp_path / "001-index.md").symlink_to(target)
    engine = FakeEngine({"https://example.com/": page("https://example.com/")})
    settings = Settings(policy_defaults=PolicySettings(allow_private_hosts=True))
    async with service_client(monkeypatch, tmp_path, engine, settings) as client:
        response = await client.post(
            "/v1/batch",
            json={
                "cwd": str(tmp_path),
                "source": "mcp",
                "urls": ["https://example.com/"],
                "out_dir": str(tmp_path),
            },
        )
        assert response.status_code == 200 and response.json()[0]["status"] == "error"
        assert not target.exists()


async def test_batch_indexes_page_errors_and_supports_explicit_overwrite(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    class Broken(FakeEngine):
        async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
            if url.endswith("bad"):
                raise RuntimeError("page failed")
            return await super().scrape(url, options)

    url = "https://example.com/"
    engine = Broken({url: page(url)})
    settings = Settings(policy_defaults=PolicySettings(allow_private_hosts=True))
    async with service_client(monkeypatch, tmp_path, engine, settings) as client:
        body = {"cwd": str(tmp_path), "urls": [url, url + "bad"], "out_dir": str(tmp_path)}
        response = await client.post("/v1/batch", json=body)
        assert response.status_code == 200
        assert [doc["status"] for doc in response.json()] == ["ok", "error"]
        assert [
            p["status"]
            for p in json.loads((tmp_path / "index.json").read_text(encoding="utf-8"))["pages"]
        ] == ["ok", "error"]
        again = await client.post("/v1/batch", json={**body, "overwrite": True})
        assert again.status_code == 200


@pytest.mark.parametrize(
    ("url", "reason", "step"),
    [
        ("http://127.0.0.1/", "Private", "policy_defaults.allow_private_hosts"),
        ("ftp://example.com/", "http and https", "http:// or https://"),
        ("https://denied.example/", "Use the dedicated reader", "Use the dedicated reader"),
    ],
)
async def test_refused_urls_explain_the_policy_reason(
    url: str, reason: str, step: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    engine = FakeEngine({url: page(url)})
    settings = Settings(
        policy=(HostPolicy(host="denied.example", deny=True, note="Use the dedicated reader"),)
    )
    async with service_client(monkeypatch, tmp_path, engine, settings) as client:
        response = await client.post("/v1/scrape", json={"cwd": str(tmp_path), "url": url})
        document = Document.model_validate(response.json())
        assert document.status == "error" and not engine.visited
        rendered = render_document(document)
        assert reason in rendered and step in rendered
        assert "Evidence: ValueError" not in rendered
