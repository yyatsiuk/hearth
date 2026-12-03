"""Rebuild the stdio discovery data from the installed tool handlers in clean homes.

Run with the locked dependencies and all bundled registrations installed:
    python -m hearth.mcp.generate_catalog
"""

import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from mcp.types import Tool

from hearth import registry
from hearth.mcp.packaged_catalog import CATALOG_FILE, Declarations
from hearth.tools.reply import ToolCatalog


def _definitions(config: str = "") -> dict[str, Tool]:
    # The handlers read settings when their decorators run. Each variant needs a fresh import.
    with TemporaryDirectory() as home:
        Path(home, "config.toml").write_text(config)
        policy = Path(home, "policy.toml")
        policy.touch()
        environment = {k: v for k, v in os.environ.items() if not k.upper().startswith("HEARTH_")}
        environment.update(HEARTH_HOME=home, HEARTH_POLICY_FILE=str(policy))
        result = subprocess.check_output(
            [
                sys.executable,
                "-P",
                "-c",
                "from hearth.daemon.tool_registry import catalog; "
                "print(catalog('all').model_dump_json())",
            ],
            env=environment,
            cwd=home,
        )
    return {
        row["name"]: Tool.model_validate(row)
        for row in ToolCatalog.model_validate_json(result).tools
    }


def main() -> None:
    optional = {entry.name for entry in registry.loaded().tools}
    if not optional:
        raise RuntimeError("Generate the catalog in a checkout with the bundled offers installed.")
    default = _definitions()
    granted = _definitions("[connected_browser]\nallow_mcp = true\n")
    any_site = _definitions("[connected_any_site]\nenabled = true\n")
    data = Declarations(
        builtins=tuple(tool for name, tool in default.items() if name not in optional),
        optional={name: default[name] for name in default if name in optional},
        granted_scrape=granted["scrape"].description or "",
        any_site_scrape=any_site["scrape"].description or "",
        any_site_evidence=any_site["evidence"].description or "",
    )
    CATALOG_FILE.write_text(data.model_dump_json(by_alias=True, exclude_none=True, indent=2) + "\n")


if __name__ == "__main__":
    main()
