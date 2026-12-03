"""The tool declarations a stdio server can list while its daemon is asleep.

Regenerate catalog.json with `python -m hearth.daemon.generate_catalog`.
"""

from functools import cache
from hashlib import sha256
from pathlib import Path

from mcp.types import Tool
from pydantic import TypeAdapter

from hearth import registry
from hearth.config import Settings
from hearth.daemon.reply_protocol import ToolCatalog
from hearth.models import Frozen
from hearth.tools.sets import ToolSet, listed

_TOOL_LIST = TypeAdapter(tuple[Tool, ...])
CATALOG_FILE = Path(__file__).with_name("catalog.json")


def finish_catalog(tools: tuple[Tool, ...]) -> ToolCatalog:
    return ToolCatalog(
        revision=sha256(_TOOL_LIST.dump_json(tools, by_alias=True)).hexdigest()[:16],
        tools=tuple(item.model_dump(mode="json", by_alias=True) for item in tools),
    )


class Declarations(Frozen):
    builtins: tuple[Tool, ...]
    optional: dict[str, Tool]
    # The complete descriptions from the same handlers under the other browser settings.
    granted_scrape: str
    any_site_scrape: str
    any_site_evidence: str


@cache
def _declarations() -> Declarations:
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


@cache
def packaged_catalog(tool_set: ToolSet) -> ToolCatalog:
    data = _declarations()
    names = listed(tool_set)
    optional = tuple(
        data.optional.get(entry.name) or entry.definition()
        for entry in registry.loaded().tools
        if names is None or entry.name in names
    )
    tools = tuple(
        _configured(tool, data, _settings())
        for tool in data.builtins
        if names is None or tool.name in names
    )
    return finish_catalog(optional + tools)
