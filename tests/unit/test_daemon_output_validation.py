"""Async request validation must not reopen policy files on the event-loop thread."""

import threading
from pathlib import Path

import pytest

from hearth.config import Settings, policy_files
from tests.support.fake_engine import FakeEngine, page
from tests.unit.test_batch_output_files import service_client


def observe_reads(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    threads: list[int] = []
    original = policy_files._read_policy

    def read(path: Path, prefix: str, *, required: bool) -> tuple[bytes, policy_files.FileStamp]:
        threads.append(threading.get_ident())
        return original(path, prefix, required=required)

    monkeypatch.setattr(policy_files, "_read_policy", read)
    return threads


async def test_daemon_output_validation_uses_loaded_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path / "runtime"))
    monkeypatch.setenv("HEARTH_POLICY_DEFAULTS__ALLOW_PRIVATE_HOSTS", "true")
    url = "https://example-forum.com/"
    async with service_client(
        monkeypatch, tmp_path, FakeEngine({url: page(url)}), Settings()
    ) as http:
        reads = observe_reads(monkeypatch)
        (tmp_path / "machine-policy.toml").write_text(
            "# reload before body validation\n", encoding="utf-8"
        )
        response = await http.post(
            "/v1/scrape",
            json={"cwd": str(tmp_path), "source": "mcp", "url": url, "save_to": "result.md"},
        )
        assert response.status_code == 200 and (tmp_path / "result.md").is_file()
        assert reads and threading.get_ident() not in reads
