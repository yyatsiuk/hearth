"""Run by a client that outlived an update (`hearth.daemon.stale`).

    python -m hearth.daemon.verify

This process holds the installed code. It brings the daemon up as any new client would and
prints one JSON line: the daemon's build and the fingerprint a client with this environment
presents. Exit 2 with an "error" line when it could not.
"""

import asyncio
import json
import sys

from pydantic import ValidationError

from hearth.config import PolicyError
from hearth.daemon.lifecycle import ensure_running
from hearth.tools.service_errors import DaemonUnavailable


def main() -> int:
    try:
        health = asyncio.run(ensure_running())
    except (DaemonUnavailable, PolicyError, ValidationError) as exc:
        # The type only: a startup error can carry local paths.
        sys.stdout.write(json.dumps({"error": type(exc).__name__}) + "\n")
        return 2
    sys.stdout.write(
        json.dumps({"build": health.build_id, "policy_hash": health.policy_hash}) + "\n"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
