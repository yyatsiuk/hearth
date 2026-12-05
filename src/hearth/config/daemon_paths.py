"""One daemon address per home, with the installation address for pre-update clients."""

import fcntl
import hashlib
import os
import sys
from pathlib import Path

from hearth.config import Paths, hearth_home

# sun_path holds 104 bytes on macOS and 108 on Linux, including the terminating NUL.
SOCKET_PATH_LIMIT = 103 if sys.platform == "darwin" else 107
# Where the socket goes when the home is too deep for it (the tmux convention).
SHORT_ROOT = Path("/tmp")  # noqa: S108 - the startup lock checks owner and mode


def package_directory() -> Path:
    return Path(__file__).resolve().parents[1]


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:8]


class DaemonPaths(Paths):
    install_id: str

    @property
    def socket(self) -> Path:
        # Aliases of one home must agree even when only one spelling fits sun_path.
        physical = self.home.resolve()
        preferred = physical / "run" / "hearthd.sock"
        if len(os.fsencode(preferred)) <= SOCKET_PATH_LIMIT:
            spelled = self.home / "run" / "hearthd.sock"
            return spelled if len(os.fsencode(spelled)) <= SOCKET_PATH_LIMIT else preferred
        return SHORT_ROOT / f"hearth-{os.getuid()}" / f"hearthd-{_digest(str(physical))}.sock"

    @property
    def install_socket(self) -> Path:
        preferred = self.home / "run" / f"hearthd-{self.install_id}.sock"
        if len(os.fsencode(preferred)) <= SOCKET_PATH_LIMIT:
            return preferred
        # bind() rejects a longer path. The home's digest keeps two homes apart, and
        # the startup lock refuses the directory unless this user owns it.
        name = f"hearthd-{_digest(str(self.home))}-{self.install_id}.sock"
        return SHORT_ROOT / f"hearth-{os.getuid()}" / name

    @property
    def lock(self) -> Path:
        return self.home / "run" / "hearthd.lock"

    def owner_active(self) -> bool:
        try:
            fd = os.open(
                self.lock.with_suffix(".owner"), os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
            )
            try:
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            finally:
                os.close(fd)
        except FileNotFoundError:
            return False
        except BlockingIOError:
            return True
        return False

    @property
    def install_lock(self) -> Path:
        return self.home / "run" / f"hearthd-{self.install_id}.lock"

    @property
    def stderr_file(self) -> Path:
        return self.home / "logs" / f"hearthd-{self.install_id}.stderr.log"


def paths() -> DaemonPaths:
    return DaemonPaths(home=hearth_home(), install_id=_digest(str(package_directory())))
