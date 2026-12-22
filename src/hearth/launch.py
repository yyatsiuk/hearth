"""The `hearth` command. `hearth mcp` runs behind a relay that answers the opening of its
session while the server imports; every other command goes straight to the CLI."""

import sys
from collections.abc import Sequence


def relayed(arguments: Sequence[str]) -> bool:
    # Windows cannot poll a pipe. Help is left on the terminal itself, to be laid out for it.
    return sys.platform != "win32" and list(arguments[:1]) == ["mcp"] and "--help" not in arguments


def _cli() -> None:
    from hearth.cli import app  # noqa: PLC0415 - the relay answers before this import

    app()


def main() -> None:
    arguments = sys.argv[1:]
    if not relayed(arguments):
        _cli()
        return
    from hearth.mcp.relay import relay  # noqa: PLC0415 - only `mcp` needs it

    relay(arguments, _cli)
