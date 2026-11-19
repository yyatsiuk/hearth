"""URL-to-Document engine."""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from hearth.engine.router import Engine

__all__ = ["Engine"]


def __getattr__(name: str) -> Any:
    # Loaded on first use: a client that imports one small helper from this package
    # (`engine.dates` for the reply header, `engine.urls`) must not load the router and
    # Playwright with it. Every CLI call and MCP server start paid for that.
    if name == "Engine":
        from hearth.engine.router import Engine  # noqa: PLC0415

        return Engine
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
