"""Compatibility entry point for `python -m hearth.mcp_server`."""

from hearth.mcp.server import main, server

__all__ = ["main", "server"]

if __name__ == "__main__":
    main()
