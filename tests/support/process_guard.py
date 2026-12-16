"""Pytest closes our pipe at session end, even when its runner receives SIGKILL."""

import sys
import time
from pathlib import Path

from hearth.daemon.processes import OwnedProcess, terminate, under_roots

# Chrome confirms that it will close a moment before its process is gone.
_CLOSING_S = 5.0


def _left(roots: tuple[Path, ...]) -> list[OwnedProcess]:
    deadline = time.monotonic() + _CLOSING_S
    while (found := under_roots(roots)) and time.monotonic() < deadline:
        time.sleep(0.2)
    return found


def main() -> None:
    roots = tuple(Path(arg).resolve() for arg in sys.argv[1:])
    sys.stdin.buffer.read()
    leaked = _left(roots)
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
