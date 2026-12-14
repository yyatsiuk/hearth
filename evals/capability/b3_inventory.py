"""A benchmark 3 arm is invalid unless every MCP server it requires connected."""

from typing import Any

from evals.capability.invalid import InvalidRun

# Names as the client reports them. Codex lists mcp__hearth; Claude lists hearth.
REQUIRED: dict[str, tuple[str, ...]] = {
    "cc_default": (),
    "cc_hearth3": ("hearth",),
    "cc_hearth_added": ("hearth",),
    "cc_hearth_public": ("hearth",),
    "cc_hearth_installed": ("hearth",),
    "cc_wigolo": ("wigolo",),
    "cc_playwright": ("playwright",),
    "cc_playwright_ext": ("playwright",),
    "cc_crawl4ai": ("crawl4ai",),
    "cc_tavily": ("tavily",),
    "cc_pagesift": ("pagesift",),
    "gk_default": (),
    "gk_hearth": ("hearth",),
    "cx_default": (),
    "cx_hearth3": ("hearth",),
}


def _has(servers: set[str], name: str) -> bool:
    return name in servers or f"mcp__{name}" in servers


def require_connected(arm: str, data: dict[str, Any]) -> None:
    """Missing or disconnected required servers are a harness invalid run, not a score."""
    if arm not in REQUIRED:
        return
    catalog = data.get("catalog")
    raw = catalog.get("servers", []) if isinstance(catalog, dict) else []
    servers = {item for item in raw if isinstance(item, str)}
    if arm == "cc_default" and servers:
        raise InvalidRun("inventory", "cc_default connected an MCP server", cause="harness")
    missing = [name for name in REQUIRED[arm] if not _has(servers, name)]
    if missing:
        raise InvalidRun("inventory", "required MCP server was not connected", cause="harness")
