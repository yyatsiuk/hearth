"""The launcher's half of a start where the daemon binds its own address (Windows).

Windows passes neither a lock nor a socket on to a child. The daemon therefore takes the
home's lock and publishes its address itself, under the start this module names.
"""

import secrets
from dataclasses import dataclass, field
from typing import Protocol

from hearth.config.child import child_context
from hearth.config.private_files import private_file_opener
from hearth.daemon import loopback, sockets
from hearth.daemon.sockets import paths
from hearth.system.files import unlink
from hearth.system.spawn import python_executable


class Process(Protocol):
    """What starting a daemon needs, from Popen or from a process with another parent."""

    @property
    def pid(self) -> int: ...

    def poll(self) -> int | None: ...

    def terminate(self) -> None: ...

    def kill(self) -> None: ...

    def wait(self, timeout: float | None = None) -> int: ...


@dataclass(frozen=True)
class Pending:
    """A daemon that was started and has not published its address yet."""

    start: str = field(default_factory=lambda: secrets.token_hex(16))

    def answered(self) -> bool:
        """Whether the published address belongs to this start."""
        endpoint = loopback.read(paths().socket)
        return endpoint is not None and endpoint.start == self.start


def unlink_stale() -> None:
    """Remove the address file of a daemon that no longer runs."""
    if not sockets.owner_active():
        unlink(paths().socket, missing_ok=True)


def spawn(pending: Pending) -> Process:
    from hearth.system.orphans import spawn_orphan  # noqa: PLC0415 - psutil, for this start only

    layout = paths()
    layout.stderr_file.parent.mkdir(parents=True, exist_ok=True)
    with open(layout.stderr_file, "wb", opener=private_file_opener):
        pass  # The child appends, so the file holds the messages of this start alone.
    context = child_context()
    return spawn_orphan(
        [python_executable(), "-P", "-m", "hearth.daemon", "--home", str(layout.home)],
        cwd=context["cwd"],
        env={**context["env"], loopback.START_ID: pending.start},
        log=layout.stderr_file,
    )
