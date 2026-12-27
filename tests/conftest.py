"""Tests never inherit the user's home configuration or machine policy."""

import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import traceback
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.support.platform import WINDOWS

# Some modules read Settings() when they are imported (hearth.mcp.server builds its tool
# descriptions from it), and pytest imports them during collection, before any fixture runs.
# Point that import at an empty home and an empty machine policy: with the machine's own
# config.toml in reach, a description test failed the day `allow_mcp` was set there.
# A short path under /tmp keeps Unix socket paths within macOS's limit. Windows has no such
# limit and no /tmp: it uses the system's temporary folder.
_IMPORT_ROOT = Path(tempfile.mkdtemp(prefix="ht-run-", dir=None if WINDOWS else "/tmp"))
(_IMPORT_ROOT / "hearth-owner.json").write_text(json.dumps({"pid": os.getpid()}), encoding="utf-8")
atexit.register(shutil.rmtree, _IMPORT_ROOT, ignore_errors=True)
(_IMPORT_ROOT / "machine-policy.toml").write_text("", encoding="utf-8")
os.environ["HEARTH_HOME"] = str(_IMPORT_ROOT / "home")
os.environ["HEARTH_POLICY_FILE"] = str(_IMPORT_ROOT / "machine-policy.toml")
# A daemon or reader that a test starts must not queue macOS text recognition work.
os.environ["_HEARTH_NO_OCR_WARM_UP"] = "1"
# Keenable is on by default. It is off for every test and every process a test starts, so these
# run today's engines alone; tests of Keenable remove this and give a fake transport.
os.environ["_HEARTH_NO_KEENABLE"] = "1"


_EVALS = Path(__file__).parents[1] / "evals"


class _TestModule(pytest.Module):
    """Skips the benchmark harness's tests where `evals/` cannot be imported.

    The harness locks files with fcntl, which Windows lacks. Only a missing fcntl that a file
    of `evals/` asked for is a skip: the same fault in hearth stays an error.
    """

    def collect(self) -> Iterable[pytest.Item | pytest.Collector]:
        try:
            return super().collect()
        except self.CollectError as error:
            cause = error.__cause__
            if isinstance(cause, ModuleNotFoundError) and cause.name == "fcntl":
                asked = Path(traceback.extract_tb(cause.__traceback__)[-1].filename)
                if asked.is_relative_to(_EVALS):
                    pytest.skip("the benchmark harness needs fcntl", allow_module_level=True)
            raise


def pytest_pycollect_makemodule(module_path: Path, parent: pytest.Collector) -> pytest.Module:
    module: pytest.Module = _TestModule.from_parent(parent, path=module_path)
    return module


@pytest.fixture(scope="session", autouse=True)
def run_process_guard(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    from hearth.system.spawn import NO_WINDOW  # noqa: PLC0415 - hearth is not imported before the home is set

    base = tmp_path_factory.getbasetemp()
    # A pipe has no PID-reuse race. A separate session survives a runner-group timeout;
    # Windows has none, and its guard ends when the pipe closes.
    log = base / "hearth-process-guard.log"
    detached: dict[str, Any] = (
        {"creationflags": NO_WINDOW} if WINDOWS else {"start_new_session": True}
    )
    with (
        log.open("wb") as output,
        subprocess.Popen(
            [sys.executable, "-m", "tests.support.process_guard", str(_IMPORT_ROOT), str(base)],
            stdin=subprocess.PIPE,
            stdout=output,
            stderr=output,
            env={**os.environ, "PYTHONUTF8": "1"},
            **detached,
        ) as guard,
    ):
        try:
            yield
        finally:
            guard.communicate(timeout=30)
    # Windows refuses to delete a file that is still open, and `output` was ours until here.
    # The venv's python.exe launcher holds it no longer than the guard: it waits for the real
    # interpreter, so nothing of the guard is left once `communicate` has returned.
    report = log.read_text(encoding="utf-8", errors="replace")
    if guard.returncode or report:
        pytest.fail(f"Test process cleanup (guard exit {guard.returncode}): {report.strip()}")
    log.unlink()


@pytest.fixture(autouse=True)
def isolated_configuration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    from hearth.system.files import TEMP_VARIABLES  # noqa: PLC0415 - see run_process_guard

    policy = tmp_path / "machine-policy.toml"
    policy.write_text("", encoding="utf-8")
    monkeypatch.setenv("HEARTH_POLICY_FILE", str(policy))
    # The open-copy and archive routes ask public services after a blocked or gone page.
    # They are on by default; tests that exercise them turn them on with a fake transport.
    monkeypatch.setenv("HEARTH_RECOVERY__ARCHIVE", "false")
    monkeypatch.setenv("HEARTH_RECOVERY__OPEN_COPY", "false")
    # macOS Unix sockets have a short path limit; pytest's descriptive paths exceed it.
    # On Windows a daemon that has only just exited can still hold a file in the folder.
    with tempfile.TemporaryDirectory(
        prefix="h-", dir=_IMPORT_ROOT, ignore_cleanup_errors=WINDOWS
    ) as home:
        monkeypatch.setenv("HEARTH_HOME", home)
        for name in TEMP_VARIABLES:
            monkeypatch.setenv(name, str(_IMPORT_ROOT))
        # A test that points HEARTH_HOME at a deep path gets the short-socket fallback;
        # keep it inside this test's directory, never the machine's /tmp/hearth-<uid>.
        monkeypatch.setattr("hearth.config.daemon_paths.SHORT_ROOT", Path(home))
        yield


@pytest.fixture(autouse=True)
def _keenable_is_never_reached(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A request with no fake transport fails its test, even where hearth catches the error."""
    reached: list[str] = []

    def refuse(request: httpx.Request) -> httpx.Response:
        reached.append(str(request.url))
        raise AssertionError("a test tried to reach Keenable")

    monkeypatch.setattr("hearth.search.keenable._network", lambda: httpx.MockTransport(refuse))
    yield
    assert not reached, "a test tried to reach Keenable"
