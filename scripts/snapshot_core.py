"""Project the mixed application files onto their core-only branches in the archived copy."""

from pathlib import Path

from snapshot_passages import Text


def project_core(root: Path) -> None:
    package = root / "src/hearth"
    _registry(package)
    _interface(package)
    _board(package)
    _connected(package)
    text = Text(package / "request_context.py")
    text.replace("# A car read gets one original, anonymous attempt. ", "# ")
    text.span(
        "# A JSON feed a topic asks for",
        "FEED_CAP_LIMIT =",
        "# A named JSON feed can be larger than the ordinary page text cap.\nFEED_CAP_LIMIT =",
    )
    text.save()
    text = Text(package / "record_places.py")
    text.replace(", which the car reader reads too.", ".")
    text.save()
    text = Text(package / "engine/documents.py")
    text.replace(" (the priced-offer kinds' travel pages)")
    text.save()


def _registry(package: Path) -> None:
    text = Text(package / "registry.py")
    text.span(
        '"""What the priced-offer',
        'section 8, The offer kinds are optional).\n"""',
        '"""Optional registrations and page hooks for the reader."""',
    )
    for line in ("import importlib\n", "import logging\n", "from functools import cache\n"):
        text.replace(line)
    text.span("log = logging.getLogger", "type ToolResult", "type ToolResult")
    text.span(
        "def _absent(", "def tool(", "def loaded() -> Registry:\n    return EMPTY\n\n\ndef tool("
    )
    text.save()

    text = Text(package / "daemon/tool_registry.py")
    text.replace(
        "    # A registered tool (the priced offers) is listed first, as `offers` always was.\n"
    )
    text.span(
        "    if entry is None and name == registry.ABSENT_TOOL:",
        "        raise ToolError(registry.NOT_INSTALLED)\n",
    )
    text.save()

    text = Text(package / "daemon/replies.py")
    text.span(
        "    # Build the catalog",
        "    tool_registry.load_tools()",
        "    tool_registry.load_tools()",
    )
    text.replace("    registry.loaded()\n")
    text.save()


def _interface(package: Path) -> None:
    text = Text(package / "cli.py")
    text.replace("from hearth import registry\n")
    text.span(
        "# The priced-offer kinds' commands",
        "app.command(added.name, hidden=added.hidden, help=added.help)(added.callback)\n",
    )
    text.span(
        '            help=(\n                "core (5 tools)',
        "            )",
        '            help="core (5 tools), small (4), research (6), or all (14). '
        'Default: mcp.tools (core)."',
    )
    text.save()

    text = Text(package / "setup.py")
    text.replace("from hearth import registry\n")
    text.span(
        '"config.toml pins another); append',
        'else "14 tools.")',
        '"config.toml pins another); append --tools all for all 14 tools."',
    )
    text.save()

    text = Text(package / "doctor.py")
    text.replace("from hearth import registry\n")
    text.drop_function("_offer_check")
    text.replace("    checks.append(_offer_check())\n")
    text.replace('check.name in {"MCP tools", "Offer kinds"}', 'check.name == "MCP tools"')
    text.save()

    text = Text(package / "tool_sets.py")
    text.span("# Default since ", "DEFAULT_TOOL_SET:", "DEFAULT_TOOL_SET:")
    text.span("# Every tool called across ", "RESEARCH_TOOLS =", "RESEARCH_TOOLS =")
    text.save()


def _board(package: Path) -> None:
    text = Text(package / "engine/job_board_line.py")
    text.span(
        '"""A job board',
        '\n"""',
        '"""Count jobs missing from the reading of a board front page."""',
    )
    text.replace("from hearth.models import Document\n\n")
    text.span(
        '    """One line for a board',
        'reading holds none."""',
        '    """Report a front page that lists more openings than the reader found."""',
    )
    text.drop_function("with_pointer")
    text.drop_line("_COUNTED = re.compile(")
    text.text = text.text.rstrip() + "\n"
    text.save()

    text = Text(package / "daemon/documents.py")
    for line in (
        "from hearth import registry",
        "from hearth.daemon.tool_support import current",
        "from hearth.engine.job_board_line import WARNING as BOARD_LIST",
        "from hearth.engine.job_board_line import with_pointer",
        "from hearth.tool_sets import listed",
    ):
        text.replace(line + "\n")
    text.span(
        '    """A job board',
        'return with_pointer(document, tool=names is None or "offers" in names)',
        "    return document",
    )
    text.save()


def _connected(package: Path) -> None:
    text = Text(package / "config.py")
    text.drop_function("ConnectedOffersSearchSettings")
    text.replace(
        "    connected_offers_search: ConnectedOffersSearchSettings = "
        "ConnectedOffersSearchSettings()\n"
    )
    text.span(
        "        # The daemon-only connected fallback",
        "        return inputs",
        "        return inputs",
    )
    text.save()

    text = Text(package / "connected_browser/service.py")
    text.span(
        "# What an automatic read follows:",
        'After = Literal["login", "check", "offers"]',
        'After = Literal["login", "check"]',
    )
    text.span(
        '        if after == "offers":',
        "        if config.connected_any_site.enabled:",
        "        if config.connected_any_site.enabled:",
    )
    text.span(
        "        offers = read.after",
        "        if read.any_site and not offers:",
        "        if not isinstance(entry, ConnectedShop) or read.any_site:",
    )
    text.span(
        "        # Only this search,",
        "        ) == listing",
        "        return not read.automatic and search_target("
        "entry.origin, entry.layout_name, url) == listing",
    )
    text.replace('if read.any_site and read.after != "offers":', "if read.any_site:")
    text.span(
        "                    automatic\n                    and after",
        "not product_target(entry.origin, entry.layout_name, url)",
        "                    automatic and not product_target("
        "entry.origin, entry.layout_name, url)",
    )
    text.save()
