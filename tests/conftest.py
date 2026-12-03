"""Tests never inherit the user's home configuration or machine policy."""

import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

# Some modules read Settings() when they are imported (hearth.mcp.server builds its tool
# descriptions from it), and pytest imports them during collection, before any fixture runs.
# Point that import at an empty home and an empty machine policy: with the machine's own
# config.toml in reach, a description test failed the day `allow_mcp` was set there.
_IMPORT_ROOT = Path(tempfile.mkdtemp(prefix="ht-run-", dir="/tmp"))
(_IMPORT_ROOT / "hearth-owner.json").write_text(json.dumps({"pid": os.getpid()}))
atexit.register(shutil.rmtree, _IMPORT_ROOT, ignore_errors=True)
(_IMPORT_ROOT / "machine-policy.toml").write_text("")
os.environ["HEARTH_HOME"] = str(_IMPORT_ROOT / "home")
os.environ["HEARTH_POLICY_FILE"] = str(_IMPORT_ROOT / "machine-policy.toml")


@pytest.fixture(scope="session", autouse=True)
def run_process_guard(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    base = tmp_path_factory.getbasetemp()
    # A pipe has no PID-reuse race. A separate session survives a runner-group timeout.
    log = base / "hearth-process-guard.log"
    with (
        log.open("w") as output,
        subprocess.Popen(
            [sys.executable, "-m", "tests.support.process_guard", str(_IMPORT_ROOT), str(base)],
            stdin=subprocess.PIPE,
            stdout=output,
            stderr=output,
            start_new_session=True,
        ) as guard,
    ):
        try:
            yield
        finally:
            guard.communicate(timeout=30)
            report = log.read_text()
            if guard.returncode or report:
                pytest.fail(
                    f"Test process cleanup (guard exit {guard.returncode}): {report.strip()}"
                )
            log.unlink()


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
    with tempfile.TemporaryDirectory(prefix="h-", dir=_IMPORT_ROOT) as home:
        monkeypatch.setenv("HEARTH_HOME", home)
        monkeypatch.setenv("TMPDIR", str(_IMPORT_ROOT))
        # A test that points HEARTH_HOME at a deep path gets the short-socket fallback;
        # keep it inside this test's directory, never the machine's /tmp/hearth-<uid>.
        monkeypatch.setattr("hearth.config.daemon_paths.SHORT_ROOT", Path(home))
        yield
