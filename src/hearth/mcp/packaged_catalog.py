"""The tool declarations a stdio server can list while its daemon is asleep.

Regenerate catalog.json with `python -m hearth.mcp.generate_catalog`.
"""

from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

from mcp.types import Tool

from hearth.config import Settings
from hearth.models import Frozen
from hearth.tools.sets import ToolSet, listed

if TYPE_CHECKING:
    from hearth.registry import RegisteredTool
    from hearth.tools.reply import ToolCatalog

CATALOG_FILE = Path(__file__).with_name("catalog.json")


class Declarations(Frozen):
    builtins: tuple[Tool, ...]
    optional: dict[str, Tool]
    # The complete descriptions from the same handlers under the other browser settings.
    granted_scrape: str
    any_site_scrape: str
    any_site_evidence: str


@cache
def declarations() -> Declarations:
    return Declarations.model_validate_json(CATALOG_FILE.read_bytes())


@cache
def _settings() -> Settings | None:
    try:
        return Settings()
    except (ValueError, OSError):
        # Like the daemon's declarations, a broken config uses the packaged defaults.
        return None


def _configured(tool: Tool, data: Declarations, settings: Settings | None) -> Tool:
    if settings is None:
        return tool
    any_site = settings.connected_any_site.enabled
    if tool.name == "evidence" and any_site:
        return tool.model_copy(update={"description": data.any_site_evidence})
    if tool.name != "scrape":
        return tool
    description = tool.description
    if settings.connected_mcp:
        description = data.any_site_scrape if any_site else data.granted_scrape
    schema = tool.input_schema
    props = schema["properties"]
    chars = {**props["max_chars"], "default": settings.output.default_max_chars}
    schema = {**schema, "properties": {**props, "max_chars": chars}}
    return tool.model_copy(update={"description": description, "input_schema": schema})


def registered_tools() -> tuple[RegisteredTool, ...]:
    from hearth.registry import loaded  # noqa: PLC0415 - optional tools load after initialize

    return loaded().tools


def _tool_list(
    tool_set: ToolSet,
    optional: tuple[Tool, ...],
    data: Declarations | None,
    settings: Settings | None,
) -> list[Tool]:
    names = listed(tool_set)
    tools = [tool for tool in optional if names is None or tool.name in names]
    if data is not None:
        tools.extend(
            _configured(tool, data, settings)
            for tool in data.builtins
            if names is None or tool.name in names
        )
    return tools


def held_tools(
    tool_set: ToolSet, optional: tuple[Tool, ...], settings: Settings | None
) -> list[Tool]:
    data = declarations() if declarations.cache_info().currsize else None
    # With no held settings, leave built-ins raw: validating connected origins can import HTTPX.
    if _settings.cache_info().currsize:
        settings = _settings()
    try:
        return _tool_list(tool_set, optional, data, settings)
    except (KeyError, TypeError):
        # A held scrape schema may lack the max_chars property the overlay expects.
        return _tool_list(tool_set, optional, data, None)


def optional_definitions(
    data: Declarations | None, registrations: tuple[RegisteredTool, ...]
) -> tuple[Tool, ...]:
    packaged = data.optional if data is not None else {}
    return tuple(packaged.get(entry.name) or entry.definition() for entry in registrations)


def packaged_catalog(tool_set: ToolSet, *, optional: tuple[Tool, ...] | None = None) -> ToolCatalog:
    from hearth.tools.catalog import finish_catalog  # noqa: PLC0415 - held in discovery

    data = declarations()
    if optional is None:
        optional = optional_definitions(data, registered_tools())
    return finish_catalog(tuple(_tool_list(tool_set, optional, data, _settings())))
