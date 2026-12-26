"""One command, `uvx hearth-reader setup`, leaves an installation that stays."""

import stat
import sys
import tomllib
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hearth.cli import app
from hearth.setup import from_uvx

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the stand-ins are shell scripts")


def _script(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


@pytest.fixture
def from_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """This program in uv's cache, and a uv that installs a hearth which notes its arguments."""
    prefix = tmp_path / "cache" / "archive-v0" / "abc"
    prefix.mkdir(parents=True)
    (tmp_path / "cache" / "CACHEDIR.TAG").touch()
    tools = tmp_path / "bin"
    _script(tools / "hearth", f'echo "$@" > {tmp_path}/ran\nexit 3\n')
    uv = _script(
        tmp_path / "uv",
        f'echo "$@" >> {tmp_path}/uv-calls\n'
        f'[ "$2" = dir ] && echo {tools}\nexit ${{UV_FAILS:-0}}\n',
    )
    monkeypatch.setenv("UV", str(uv))
    monkeypatch.setattr(sys, "prefix", str(prefix))
    return tmp_path


def test_setup_from_uvx_installs_and_continues_there(
    from_cache: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "argv", ["hearth-reader", "setup", "--no-search", "--quick"])
    result = CliRunner().invoke(app, ["setup", "--no-search", "--quick"])
    calls = (from_cache / "uv-calls").read_text(encoding="utf-8").splitlines()
    assert calls[0] == "tool install --quiet --upgrade hearth-reader"
    assert (from_cache / "ran").read_text(encoding="utf-8").strip() == "setup --no-search --quick"
    assert result.exit_code == 3
    assert "uv tool update-shell" in result.output


def test_a_failed_install_says_how_to_see_why(
    from_cache: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("UV_FAILS", "1")
    monkeypatch.setattr(sys, "argv", ["hearth-reader", "setup"])
    result = CliRunner().invoke(app, ["setup"])
    assert result.exit_code != 0
    assert "uv tool install hearth-reader" in result.output
    assert not (from_cache / "ran").exists()


def test_an_installed_or_a_project_hearth_sets_up_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `uv run` names uv too, and a virtual environment holds the cache mark itself.
    monkeypatch.setenv("UV", "/usr/local/bin/uv")
    (tmp_path / "venv").mkdir()
    (tmp_path / "venv" / "CACHEDIR.TAG").touch()
    monkeypatch.setattr(sys, "prefix", str(tmp_path / "venv"))
    assert not from_uvx.runs_from_cache()


def test_the_package_name_is_a_command() -> None:
    project = Path(__file__).resolve().parents[2] / "pyproject.toml"
    scripts = tomllib.loads(project.read_text(encoding="utf-8"))["project"]["scripts"]
    assert scripts[from_uvx.PACKAGE] == scripts["hearth"]
