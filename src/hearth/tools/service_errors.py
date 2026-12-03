"""Service errors shared by clients and transport, including already-open stdio sessions."""

import sys
from typing import TYPE_CHECKING

# An MCP facade started before the update catches the original classes from one_shot.
# Keep their identity if that module is already loaded when the transport first opens.
_previous = sys.modules.get("hearth.daemon.one_shot")
if TYPE_CHECKING or _previous is None or not hasattr(_previous, "DaemonUnavailable"):

    class DaemonUnavailable(RuntimeError):
        """A normal client-visible startup or transport failure."""

    class ServiceError(RuntimeError):
        def __init__(self, message: str, status: int | None = None) -> None:
            super().__init__(message)
            self.status = status
else:
    DaemonUnavailable = _previous.DaemonUnavailable
    ServiceError = _previous.ServiceError
