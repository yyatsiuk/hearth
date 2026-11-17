"""Tests never inherit the user's home configuration or machine policy."""

import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolated_configuration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    policy = tmp_path / "machine-policy.toml"
    policy.write_text("")
    monkeypatch.setenv("HEARTH_POLICY_FILE", str(policy))
    # The open-copy and archive routes ask public services after a blocked or gone page.
    # They are on by default; tests that exercise them turn them on with a fake transport.
    monkeypatch.setenv("HEARTH_RECOVERY__ARCHIVE", "false")
    monkeypatch.setenv("HEARTH_RECOVERY__OPEN_COPY", "false")
    # macOS Unix sockets have a short path limit; pytest's descriptive paths exceed it.
    with tempfile.TemporaryDirectory(prefix="ht-", dir="/tmp") as home:
        monkeypatch.setenv("HEARTH_HOME", home)
        # A test that points HEARTH_HOME at a deep path gets the short-socket fallback;
        # keep it inside this test's directory, never the machine's /tmp/hearth-<uid>.
        monkeypatch.setattr("hearth.daemon.paths.SHORT_ROOT", Path(home))
        yield
