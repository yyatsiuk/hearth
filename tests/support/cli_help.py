"""Command-line help as plain text at a fixed width, the same on every machine.

Typer renders help through Rich. CI machines that set GITHUB_ACTIONS or FORCE_COLOR make
Typer force a terminal, and on Windows Rich then colours it: every `--flag` is split by
escape codes and a table is cut at the default 80 columns. A test that looks for a flag in
help text asks for the plain form here.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from unittest import mock

import typer
from typer import rich_utils
from typer.testing import CliRunner

WIDTH = 240


@contextmanager
def plain_help(width: int = WIDTH) -> Iterator[None]:
    """Typer's Rich console without colour, forced terminal or a width of its own choosing."""
    with (
        mock.patch.object(rich_utils, "FORCE_TERMINAL", False),
        mock.patch.object(rich_utils, "COLOR_SYSTEM", None),
        mock.patch.object(rich_utils, "MAX_WIDTH", width),
    ):
        yield


def help_text(app: typer.Typer, *command: str, width: int = WIDTH) -> str:
    """What `<command> --help` prints."""
    with plain_help(width):
        result = CliRunner().invoke(app, [*command, "--help"], env={"COLUMNS": str(width)})
    assert result.exit_code == 0, result.output
    output: Any = result.output
    return str(output)
