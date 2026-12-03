"""Print each tool set's MCP tool definitions as canonical JSON, to compare two checkouts.

    env HEARTH_HOME=$(mktemp -d) .venv/bin/python evals/tools/tool_definitions.py > branch.json
    env HEARTH_HOME=$(mktemp -d) PYTHONPATH=<other checkout>/src \
        .venv/bin/python evals/tools/tool_definitions.py > main.json
    cmp main.json branch.json

The definitions are the packaged catalog (`daemon/tool_registry.catalog`), the one the
daemon serves, with its revision. Give it set names to print only those sets.
"""

from __future__ import annotations

import json
import sys

from hearth.daemon.tool_registry import catalog
from hearth.tools.sets import TOOL_SETS


def main() -> None:
    sets = sys.argv[1:] or list(TOOL_SETS)
    listing = {}
    for name in sets:
        found = catalog(name)  # type: ignore[arg-type]
        listing[name] = {"revision": found.revision, "tools": list(found.tools)}
    json.dump(listing, sys.stdout, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
