import asyncio
import os
import subprocess
from pathlib import Path

import psutil
import pytest

from hearth.config import Settings, hearth_home
from hearth.config.child import child_context
from hearth.config.daemon_paths import package_directory
from hearth.daemon import lifecycle, stale
from hearth.daemon.processes import identify
from hearth.engine.pdf.reader import read_pdf
from hearth.engine.table.read import _worker
from hearth.reading.focus import Focus
from tests.support.pdf_builder import PdfBuilder
from tests.unit.engine.test_pdf import resource


def test_nested_children_preserve_relative_config_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = hearth_home()
    caller = tmp_path / "client"
    caller.mkdir()
    monkeypatch.chdir(caller)
    (home / "config.toml").write_text(
        '[browser]\nchrome_app = "bin/chrome"\n[output]\nextra_roots = ["exports"]\n'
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


@pytest.mark.parametrize("folder", ["package", "empty_json"])
async def test_children_run_outside_the_callers_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, folder: str
) -> None:
    home = hearth_home()
    caller = package_directory() if folder == "package" else home / "caller"
    if folder == "empty_json":
        caller.mkdir()
        (caller / "json.py").touch()
    caller = caller.resolve()
    monkeypatch.chdir(caller)
    # Relative home, machine policy and file arguments still belong to the caller.
    if folder == "empty_json":
        monkeypatch.setenv("HEARTH_HOME", "..")
    policy = Path(os.environ["HEARTH_POLICY_FILE"])
    monkeypatch.setenv("HEARTH_POLICY_FILE", str(policy.relative_to(caller, walk_up=True)))
    popen = subprocess.Popen

    def checked_popen(args, **kwargs):
        if "-m" in args and args[args.index("-m") + 1].startswith("hearth."):
            assert args[1] == "-P"
            assert Path(kwargs["cwd"]).samefile(home)
        return popen(args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", checked_popen)
    try:
        health = await lifecycle.ensure_running()
        owned = identify(psutil.Process(health.pid))
        assert owned and owned.directory == home.resolve()
        assert (await stale.ask_installed_code()).policy_hash == health.policy_hash
    finally:
        await lifecycle.stop_daemon()
    table = tmp_path / "input.csv"
    table.write_text("name,value\nfixture,13\n")
    deadline = asyncio.get_running_loop().time() + 10
    body = await _worker(table.relative_to(caller, walk_up=True), Focus("", 500), "utf-8", deadline)
    assert "fixture" in body
    pdf = PdfBuilder().page().text(50, 50, "Working directory check").build()
    assert "Working directory check" in read_pdf(resource(pdf)).markdown
    assert not list((caller / "__pycache__").glob("json.*.pyc"))
