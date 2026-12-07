"""End the benchmark-owned process group when its driver disappears."""

import os
import signal
import subprocess
import sys
import threading


def watch_parent(descriptor: int) -> None:
    # Only the driver holds the write end. The read unblocks on exit, including SIGKILL.
    if not os.read(descriptor, 1):
        os.killpg(os.getpgrp(), signal.SIGKILL)


if __name__ == "__main__":
    threading.Thread(target=watch_parent, args=(int(sys.argv[1]),), daemon=True).start()
    # Start in our own, already isolated process group; keep pipe and lock out of the client.
    code = subprocess.call(sys.argv[2:])  # noqa: S603
    sys.exit(code if code >= 0 else 128 - code)
