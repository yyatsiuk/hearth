"""Environment policy changes must not reuse or authorize a foreign daemon."""

from pathlib import Path

import pytest

from hearth.config import Settings
from hearth.daemon import client as client_module
from hearth.daemon import lifecycle
from hearth.daemon.schemas import Health, ScrapeRequest
from tests.support.fake_engine import FakeEngine, page
from tests.unit.test_batch_output_files import service_client


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("HEARTH_POLICY", '[{"host":"example-forum.com","deny":true}]'),
        ("HEARTH_POLICY_DEFAULTS__ALLOW_PRIVATE_HOSTS", "false"),
        ("HEARTH_POLICY_DEFAULTS__DEFAULT_MIN_INTERVAL_S", "3"),
        ("HEARTH_POLICY_DEFAULTS__DEFAULT_MAX_CONCURRENCY", "1"),
        ("HEARTH_POLICY_DEFAULTS__DEFAULT_JITTER_S", "2"),
    ],
)
async def test_environment_policy_requires_daemon_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str, value: str
) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path / "runtime"))
    monkeypatch.setenv("HEARTH_POLICY_DEFAULTS__ALLOW_PRIVATE_HOSTS", "true")
    async with service_client(monkeypatch, tmp_path, FakeEngine(), Settings()) as http:
        health = Health.model_validate((await http.get("/v1/health")).json())
        monkeypatch.setenv(key, value)

        async def probe() -> Health:
            return health

        async def stop(*, expected_pid: int, presented: object) -> bool:
            assert expected_pid == health.pid
            raise RuntimeError("replacement requested")

        monkeypatch.setattr(lifecycle, "probe_health", probe)
        monkeypatch.setattr(lifecycle, "replace_daemon", stop)
        with pytest.raises(RuntimeError, match="replacement requested"):
            await lifecycle.ensure_running()


async def test_environment_policy_mismatch_refused_before_fetch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path / "runtime"))
    monkeypatch.setenv("HEARTH_POLICY_DEFAULTS__ALLOW_PRIVATE_HOSTS", "true")
    url = "https://example-forum.com/"
    engine = FakeEngine({url: page(url)})
    async with service_client(monkeypatch, tmp_path, engine, Settings()) as http:
        health = Health.model_validate((await http.get("/v1/health")).json())
        monkeypatch.setenv("HEARTH_POLICY", '[{"host":"example-forum.com","deny":true}]')

        async def unchanged() -> Health:
            return health

        # Simulate a daemon replaced between handshake and request: the request itself
        # must reject the foreign policy, independent of lifecycle's replacement check.
        monkeypatch.setattr(client_module, "ensure_running", unchanged)
        client = client_module.ServiceClient()
        await client._http.aclose()
        client._http = http
        with pytest.raises(client_module.ServiceError, match="409"):
            await client.scrape(ScrapeRequest(cwd=str(tmp_path), url=url))
        assert not engine.visited
