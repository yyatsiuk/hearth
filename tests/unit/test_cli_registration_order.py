"""`hearth --help` prints commands in registration order, which is the import order of the
modules in `hearth/cli/__init__.py`; a reordered import silently reorders the help."""

import typer

from hearth.cli import app


def test_commands_and_groups_keep_their_registration_order() -> None:
    root = typer.main.get_command(app)
    commands = [name for name, command in root.commands.items() if not hasattr(command, "commands")]
    groups = [name for name, command in root.commands.items() if hasattr(command, "commands")]
    assert commands == [
        "availability",
        "cars",
        "scrape",
        "outline",
        "search",
        "evidence",
        "batch-search",
        "batch-scrape",
        "changes",
        "map",
        "crawl",
        "crawl-status",
        "mcp",
        "setup",
        "doctor",
        "stats",
        "reads",
        "unlock",
        "passes",
        "eval",
    ]
    assert groups == ["daemon", "library", "cache", "browser", "recovery", "offers"]
