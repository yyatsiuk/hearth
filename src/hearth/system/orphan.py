"""Start one program and exit, so that the program has no living parent.

Run by path with an isolated interpreter, so it imports the standard library only.
`hearth.system.orphans` is the caller and says why.
"""

import os
import subprocess
import sys


def main(log: str, launcher: str, *command: str) -> None:
    # The interpreter that runs this file removed the variable from its own environment.
    env = {**os.environ, **({"__PYVENV_LAUNCHER__": launcher} if launcher else {})}
    with open(log, "ab") as output:  # noqa: PTH123 - standard library start-up only
        sys.stdout.write(str(_start(command, env, output.fileno()).pid))


def _start(command: tuple[str, ...], env: dict[str, str], output: int) -> subprocess.Popen[bytes]:
    if sys.platform != "win32":
        return subprocess.Popen(  # noqa: S603 - hearth's own command
            command,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=output,
            start_new_session=True,
        )

    def start(flags: int) -> subprocess.Popen[bytes]:
        return subprocess.Popen(  # noqa: S603 - hearth's own command
            command,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=output,
            creationflags=flags,
        )

    # Not DETACHED_PROCESS: without any console, each console child would open a window.
    flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    try:
        # A job can end everything in it together with the agent's session.
        return start(flags | subprocess.CREATE_BREAKAWAY_FROM_JOB)
    except PermissionError:
        return start(flags)  # This job may not be left.


if __name__ == "__main__":
    main(*sys.argv[1:])
