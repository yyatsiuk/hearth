"""The real client asks the daemon for spare reads; a blocked page gives way to the next."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest

from hearth.config import PolicySettings, Settings
from hearth.daemon import client as client_module
from hearth.daemon.client import ServiceClient
from hearth.daemon.schemas import EvidenceReadRequest
from tests.support.fake_engine import FakeEngine, page
from tests.unit.test_batch_output_files import service_client

SETTINGS = Settings(policy_defaults=PolicySettings(allow_private_hosts=True))


@asynccontextmanager
async def daemon_client(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, engine: FakeEngine
) -> AsyncIterator[ServiceClient]:
    """A real daemon app and the real client talking to it; only the lifecycle checks (start
    the daemon, present its policy fingerprint) are left out."""
    async with service_client(monkeypatch, tmp_path, engine, SETTINGS) as http:
        app = http._transport.app  # type: ignore[attr-defined]

        async def running() -> None:
            return None

        async def presented() -> str:
            return SETTINGS.policy_hash

        monkeypatch.setattr(client_module, "ensure_running", running)
        monkeypatch.setattr(client_module, "presented_policy_hash", presented)
        client = ServiceClient()
        await client._http.aclose()
        client._http = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://hearth"
        )
        try:
            yield client
        finally:
            await client._http.aclose()


async def test_the_client_asks_for_spares_and_gets_the_next_result_for_a_blocked_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    urls = [f"https://docs.example.com/{name}" for name in ("a", "b", "c")]
    blocked = page(urls[1]).model_copy(update={"status": "blocked", "markdown": ""})
    engine = FakeEngine({urls[0]: page(urls[0]), urls[1]: blocked, urls[2]: page(urls[2])})
    async with daemon_client(monkeypatch, tmp_path, engine) as client:
        body = EvidenceReadRequest(cwd=str(tmp_path), urls=tuple(urls), pages=2, wait_s=3)
        reply = await client.evidence_read(body)
    assert engine.visited == urls
    assert [p.document.status for p in reply.pages if p.document] == ["ok", "blocked", "ok"]
