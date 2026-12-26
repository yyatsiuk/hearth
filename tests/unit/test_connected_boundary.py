"""Connected reads must remain explicit, uncached and isolated from public fetches."""

import asyncio
import json
import struct
import sys
from pathlib import Path

import pytest

import hearth.daemon.app as app_module
from hearth.cache.store import SQLiteCache
from hearth.config import ConnectedBrowserSettings, PolicySettings, Settings
from hearth.connected_browser.protocol import EXTENSION_ID, Hello
from hearth.connected_browser.service import ConnectedBrowser
from hearth.models import Document, ScrapeOptions
from hearth.policy.gate import PolicyGate
from tests.support.fake_engine import FakeEngine, page
from tests.support.platform import needs_connected_browser
from tests.unit.test_batch_output_files import service_client


@pytest.mark.parametrize("enabled", [False, True])
async def test_mcp_requires_opt_in_and_connected_never_calls_public_or_cache(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    enabled: bool,
) -> None:
    visits = []

    async def connected(self: ConnectedBrowser, url: str, options: ScrapeOptions) -> Document:
        visits.append(url)
        return page(url).model_copy(update={"status": "blocked", "tier": "connected_browser"})

    def no_cache(*args: object, **kwargs: object) -> None:
        raise AssertionError("Connected reads must not touch public cache")

    monkeypatch.setattr(ConnectedBrowser, "scrape", connected)
    monkeypatch.setattr(SQLiteCache, "get", no_cache)
    monkeypatch.setattr(SQLiteCache, "put", no_cache)
    engine = FakeEngine()
    request = {
        "cwd": str(tmp_path),
        "url": "https://example-forum.com/a",
        "browser": "connected",
        "source": "mcp",
    }
    settings = Settings(connected_browser=ConnectedBrowserSettings(allow_mcp=enabled))
    async with service_client(monkeypatch, tmp_path, engine, settings) as client:
        response = await client.post("/v1/scrape", json=request)
        assert response.status_code == (200 if enabled else 400)
        assert len(visits) == int(enabled)
        assert not engine.visited


async def test_public_wall_does_not_try_connected(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    async def forbidden(*args: object, **kwargs: object) -> Document:
        raise AssertionError("Public reads must not escalate into the user's browser")

    monkeypatch.setattr(ConnectedBrowser, "scrape", forbidden)
    url = "https://example-forum.com/a"
    engine = FakeEngine({url: page(url).model_copy(update={"status": "blocked"})})
    settings = Settings(policy_defaults=PolicySettings(allow_private_hosts=True))
    async with service_client(monkeypatch, tmp_path, engine, settings) as client:
        result = await client.post("/v1/scrape", json={"cwd": str(tmp_path), "url": url})
        assert result.status_code == 200 and result.json()["status"] == "blocked"


@pytest.mark.connected
@needs_connected_browser
async def test_stale_extension_gets_named_update_before_daemon_connection(tmp_path: Path) -> None:
    (tmp_path / "json.py").write_text(
        "raise RuntimeError('Untrusted working directory import')", encoding="utf-8"
    )
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-P",
        "-m",
        "hearth.connected_browser.native",
        "--socket",
        str(tmp_path / "does-not-exist.sock"),
        f"chrome-extension://{EXTENSION_ID}/",
        cwd=tmp_path,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    body = json.dumps({"type": "hello", "version": 0, "connected": True}).encode()
    stdout, _ = await asyncio.wait_for(process.communicate(struct.pack("=I", len(body)) + body), 5)
    assert struct.unpack("=I", stdout[:4])[0] == len(stdout[4:])
    assert json.loads(stdout[4:]) == {"type": "update_required", "update": "extension"}


async def test_invalid_capture_fails_only_read_not_connected_session(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    browser = ConnectedBrowser(PolicyGate(Settings()))
    monkeypatch.setattr(app_module, "ConnectedBrowser", lambda gate: browser)
    async with service_client(monkeypatch, tmp_path, FakeEngine(), Settings()) as client:
        hello = Hello(version=1, connected=True, origins=("https://example-forum.com",))
        response = await client.post("/v1/browser/connect", json=hello.model_dump())
        session = response.json()["session"]
        task = asyncio.create_task(browser.scrape("https://example-forum.com/a", ScrapeOptions()))
        command = await browser.next_command(session)
        malformed = await client.post(
            "/v1/browser/event",
            headers={"X-Hearth-Browser": session},
            json={"type": "result", "id": command["id"], "bad": "malformed capture"},
        )
        assert malformed.status_code == 200 and malformed.json() == {"ok": False}
        assert (await task).error == "Connected browser: capture_failed"
        assert browser.status()["connected"]
