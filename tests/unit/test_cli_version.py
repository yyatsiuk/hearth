"""`hearth --version` names the installed version (the bug form asks for it)."""

from typer.testing import CliRunner

import hearth
from hearth.cli import app


def test_version_flag_prints_the_package_version() -> None:
    result = CliRunner().invoke(app, ["--version"])
    assert result.exit_code == 0
    assert result.output.strip() == f"hearth {hearth.__version__}"
