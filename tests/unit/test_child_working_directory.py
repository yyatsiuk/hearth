import ast
import asyncio
import os
import subprocess
import sys
from collections.abc import Sequence
from itertools import pairwise
from pathlib import Path
from typing import Any

import psutil
import pytest

from hearth.config import Settings, hearth_home
from hearth.config.child import child_context
from hearth.config.daemon_paths import package_directory, paths
from hearth.connected_browser.install import install
from hearth.daemon import lifecycle, stale
from hearth.daemon.processes import identify
from hearth.engine.pdf import ocr
from hearth.engine.pdf.reader import read_pdf
from hearth.engine.table.read import _worker
from hearth.engine.video.reader import _extract_document
from hearth.mcp.generate_catalog import _definitions
from hearth.reading.focus import Focus
from hearth.system.spawn import python_environment, python_executable
from tests.support.pdf_builder import PdfBuilder
from tests.support.platform import posix_shell
from tests.unit.engine.test_pdf import resource


def test_nested_children_preserve_relative_config_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = hearth_home()
    caller = tmp_path / "client"
    caller.mkdir()
    monkeypatch.chdir(caller)
    (home / "config.toml").write_text(
        '[browser]\nchrome_app = "bin/chrome"\n[output]\nextra_roots = ["exports"]\n',
        encoding="utf-8",
    )
    for _ in range(2):
        context = child_context()
        # Model the installed verifier starting the daemon from its own safe directory.
        monkeypatch.chdir(context["cwd"])
        for name, value in context["env"].items():
            if os.environ.get(name) != value:
                monkeypatch.setenv(name, value)
        settings = Settings()
        assert settings.browser.chrome_app == caller / "bin/chrome"
        assert settings.output.extra_roots == (str(caller / "exports"),)


@pytest.fixture(params=["package", "empty_json"])
def caller(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = hearth_home()
    (home / "json.py").touch()
    if request.param == "package":
        directory = package_directory()
    else:
        directory = home / "caller"
        directory.mkdir()
        (directory / "json.py").touch()
    directory = directory.resolve()
    monkeypatch.chdir(directory)
    if request.param == "empty_json":
        monkeypatch.setenv("HEARTH_HOME", "..")
    return directory


def _command(args: Sequence[str]) -> list[str]:
    """The child's own command, also where the isolated start helper runs it (Windows)."""
    return list(args[6:] if list(args[1:3]) == ["-I", "-S"] else args)


def _check_python(args: Sequence[str], kwargs: dict[str, Any], home: Path) -> None:
    assert _command(args)[:2] == [python_executable(), "-P"], "child missing Python safe-path flag"
    assert kwargs["env"].items() >= python_environment().items()
    assert Path(kwargs["cwd"]).samefile(home)
    assert (home / "json.py").is_file()


def _seen_from(caller: Path, path: Path) -> Path:
    """`path` relative to the caller; no relative path leads to another Windows drive."""
    return path.relative_to(caller, walk_up=True) if path.drive == caller.drive else path


def test_every_python_child_is_started_without_its_directory_on_the_import_path() -> None:
    # -P leaves the working directory out of sys.path; -I does that and ignores the environment.
    flags = {}
    for path in package_directory().rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            words = node.args if isinstance(node, ast.Call) else getattr(node, "elts", [])
            for program, flag in pairwise(words):
                if ast.unparse(program) == "python_executable()":
                    flags[f"{path.name}:{program.lineno}"] = ast.unparse(flag)
    assert len(flags) >= 9 and set(flags.values()) <= {"'-P'", "'-I'"}, flags
    for flag in ("-P", "-I"):
        code = "import sys; print(sys.flags.safe_path, '' in sys.path)"
        shown = subprocess.check_output([sys.executable, flag, "-c", code], encoding="utf-8")
        assert shown.split() == ["True", "False"]


@pytest.mark.slow
async def test_children_run_outside_the_callers_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caller: Path
) -> None:
    home = hearth_home()
    # Relative machine policy and file arguments still belong to the caller.
    policy = Path(os.environ["HEARTH_POLICY_FILE"])
    monkeypatch.setenv("HEARTH_POLICY_FILE", str(_seen_from(caller, policy)))
    spawn = asyncio.create_subprocess_exec
    sync_calls: set[str] = set()
    async_calls: set[str] = set()
    daemons: list[subprocess.Popen[bytes]] = []

    class CheckedPopen(subprocess.Popen):  # a class, as `Popen[bytes]` in an annotation needs
        def __init__(self, args, **kwargs):
            if args[0] == python_executable():
                _check_python(args, kwargs, home)
                sync_calls.add(_command(args)[3])
            super().__init__(args, **kwargs)
            if list(args[1:4]) == ["-P", "-m", "hearth.daemon"]:
                daemons.append(self)

    async def checked_spawn(*args, **kwargs):
        _check_python(args, kwargs, home)
        async_calls.add(args[3])
        return await spawn(*args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", CheckedPopen)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", checked_spawn)
    try:
        health = await lifecycle.ensure_running()
        owned = identify(psutil.Process(health.pid))
        assert owned and owned.directory == home.resolve()
        assert (await stale.ask_installed_code()).policy_hash == health.policy_hash
    finally:
        await lifecycle.stop_daemon()
        for process in daemons:
            await asyncio.to_thread(process.wait, timeout=10)
    table = tmp_path / "input.csv"
    table.write_text("name,value\nfixture,13\n", encoding="utf-8")
    deadline = asyncio.get_running_loop().time() + 10
    body = await _worker(_seen_from(caller, table), Focus("", 500), "utf-8", deadline)
    assert "fixture" in body
    pdf = PdfBuilder().page().text(50, 50, "Working directory check").build()
    assert "Working directory check" in read_pdf(resource(pdf)).markdown
    assert {"hearth.daemon", "hearth.engine.pdf.reader"} <= sync_calls
    assert async_calls == {"hearth.daemon.verify", "hearth.engine.table.scan"}
    for directory in (caller, home):
        assert not list((directory / "__pycache__").glob("json.*.pyc"))


@pytest.mark.usefixtures("real_ocr_warm_up")
async def test_optional_workers_set_safe_path_before_launch(
    caller: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Capture the OCR (including warm-up), video and catalog launches before any native
    # library or network work. The catalog creates its own new, temporary Hearth home.
    class LaunchChecked(Exception):
        pass

    def checked_popen(args, **kwargs):
        child_home = Path(kwargs["env"]["HEARTH_HOME"])
        if "-c" in args:  # The catalog generator launches inline Python.
            assert child_home.is_dir() and not child_home.samefile(caller)
            (child_home / "json.py").touch()
        else:
            assert child_home.samefile(hearth_home())
        _check_python(args, kwargs, child_home)
        raise LaunchChecked

    async def checked_spawn(*args, **kwargs):  # the video worker's start on Windows
        checked_popen(args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", checked_popen)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", checked_spawn)
    with pytest.raises(LaunchChecked):
        ocr.sample_check(0)
    if sys.platform == "darwin":  # Only Apple's engine has a slow first run.
        with pytest.raises(LaunchChecked):
            ocr.start_warm_up()
    with pytest.raises(LaunchChecked):
        await _extract_document("", 1)
    with pytest.raises(LaunchChecked):
        _definitions()


@posix_shell
@pytest.mark.connected
def test_native_launcher_imports_from_its_installed_environment(
    caller: Path, tmp_path: Path
) -> None:
    # Stage only in a temporary owned Chrome directory. The help path opens no connection.
    layout = paths().model_copy(update={"home": hearth_home().resolve()})
    chrome = tmp_path / "chrome"
    chrome.mkdir(mode=0o700)
    launcher = install(layout, chrome).parent / "native-host"
    script = launcher.read_text(encoding="utf-8")
    assert 'cd "$HEARTH_HOME" || exit 1' in script
    assert " -P -m hearth.connected_browser.native " in script
    result = subprocess.run([str(launcher), "--help"], cwd=caller, capture_output=True, check=True)
    assert b"--socket" in result.stdout
