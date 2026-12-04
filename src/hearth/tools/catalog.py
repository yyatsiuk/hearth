"""Assemble a wire catalog and the revision that identifies its declarations."""

from hashlib import sha256

from mcp.types import Tool
from pydantic import TypeAdapter

from hearth.tools.reply import ToolCatalog

_TOOL_LIST = TypeAdapter(tuple[Tool, ...])


def finish_catalog(tools: tuple[Tool, ...]) -> ToolCatalog:
    return ToolCatalog(
        revision=sha256(_TOOL_LIST.dump_json(tools, by_alias=True)).hexdigest()[:16],
        tools=tuple(item.model_dump(mode="json", by_alias=True) for item in tools),
    )
