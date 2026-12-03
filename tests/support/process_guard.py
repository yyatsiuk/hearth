"""Pytest closes our pipe at session end, even when its runner receives SIGKILL."""

import sys
from pathlib import Path

from hearth.daemon.processes import terminate, under_roots


def main() -> None:
    roots = tuple(Path(arg).resolve() for arg in sys.argv[1:])
    sys.stdin.buffer.read()
    leaked = under_roots(roots)
    # Stop producers before reclaiming their browsers, including one launched during exit.
    for item in leaked:
        print(item.describe(), flush=True)
    terminate(item for item in leaked if item.kind == "hearth daemon")
    remaining = under_roots(roots)
    for item in remaining:
        if item not in leaked:
            print(item.describe(), flush=True)
    terminate(remaining)


if __name__ == "__main__":
    main()
