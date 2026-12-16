"""Policy identities must survive daemon reuse and diagnostics boundaries."""

from pathlib import Path

import pytest

from hearth import __version__
from hearth.config import PolicySettings, Settings
from hearth.daemon import lifecycle
from hearth.tools.requests import Health
from tests.support.fake_engine import FakeEngine, page
from tests.unit.test_batch_output_files import service_client


@pytest.mark.parametrize("change", ["content", "path", "absent"])
async def test_daemon_replaced_when_client_policy_differs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    path = tmp_path / "machine-policy.toml"
    old = Settings()
    if change == "content":
        path.write_text('[[policy]]\nhost="example-forum.com"\ndeny=true\n', encoding="utf-8")
    elif change == "path":
        other = tmp_path / "other-policy.toml"
        other.write_text("", encoding="utf-8")
        monkeypatch.setenv("HEARTH_POLICY_FILE", str(other))
    else:
        monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
        (tmp_path / "config.toml").write_text("", encoding="utf-8")
    wanted = Settings()
    current = Health(version=__version__, build_id="b", pid=1).model_copy(
        update={"policy_identity": old.policy_identity, "policy_hash": old.policy_hash}
    )
    replaced = False

    async def probe() -> Health:
        return current

    async def stop(*, expected_pid: int, presented: object) -> bool:
        nonlocal current, replaced
        replaced = True
        current = current.model_copy(
            update={
                "pid": 2,
                "policy_identity": wanted.policy_identity,
                "policy_hash": wanted.policy_hash,
            }
        )
        return True

    monkeypatch.setattr(lifecycle, "build_id", lambda: "b")
    monkeypatch.setattr(lifecycle, "LOADED_BUILD", "b")  # a client started with this code
    monkeypatch.setattr(lifecycle, "probe_health", probe)
    monkeypatch.setattr(lifecycle, "replace_daemon", stop)
    await lifecycle.ensure_running()
    assert replaced


async def test_health_reports_loaded_files_and_invalid_reload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = Settings(policy_defaults=PolicySettings(allow_private_hosts=True))
    async with service_client(monkeypatch, tmp_path, FakeEngine(), settings) as client:
        health = (await client.get("/v1/health")).json()
        assert health.get("policy_identity") == [
            identity.model_dump(mode="json") for identity in settings.policy_identity
        ]
        (tmp_path / "machine-policy.toml").write_text("[broken", encoding="utf-8")
        broken = (await client.get("/v1/health")).json()
        assert broken.get("policy_error")
        assert broken["policy_identity"] == health["policy_identity"]


async def test_foreign_policy_request_refused_before_any_fetch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = "https://example-forum.com/"
    engine = FakeEngine({url: page(url)})
    settings = Settings(policy_defaults=PolicySettings(allow_private_hosts=True))
    async with service_client(monkeypatch, tmp_path, engine, settings) as client:
        result = await client.post(
            "/v1/scrape",
            json={"cwd": str(tmp_path), "url": url},
            headers={"X-Hearth-Policy": "foreign-policy"},
        )
        assert result.status_code == 409
        assert not engine.visited


async def test_stricter_explicit_bulk_defaults_refuse_daemon_reuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = "https://example-forum.com/"
    engine = FakeEngine({url: page(url)})
    loaded = Settings(policy_defaults=PolicySettings(allow_private_hosts=True))
    stricter = Settings(
        policy_defaults=PolicySettings(
            allow_private_hosts=True, default_max_concurrency=2, default_min_interval_s=1
        )
    )
    async with service_client(monkeypatch, tmp_path, engine, loaded) as client:
        result = await client.post(
            "/v1/scrape",
            json={"cwd": str(tmp_path), "url": url},
            headers={"X-Hearth-Policy": stricter.policy_hash},
        )
        assert result.status_code == 409
        assert not engine.visited
