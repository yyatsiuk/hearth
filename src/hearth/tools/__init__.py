"""Shared tool contracts and handler decorators."""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from hearth.tools.registration import cli_tool, tool

__all__ = ["cli_tool", "tool"]


def __getattr__(name: str) -> Any:
    # Clients use the wire types without loading the MCP SDK or handler managers.
    if name in __all__:
        from hearth.tools import registration  # noqa: PLC0415

        return getattr(registration, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
