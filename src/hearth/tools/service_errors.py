"""DaemonUnavailable means the daemon is unreachable. ServiceError reports a failed request."""

SESSION_OUTDATED = (
    "hearth was updated while this session was open, and this session's hearth "
    "server could not follow the update. Reconnect hearth in this session, or "
    "start a new session."
)


def incomplete_request(reason: str) -> str:
    return f"Hearth could not complete this request: {reason}"


class DaemonUnavailable(RuntimeError):
    """The client could not start or reach the daemon."""


class ServiceError(RuntimeError):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status
