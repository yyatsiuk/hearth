"""DaemonUnavailable means the daemon is unreachable. ServiceError reports a failed request."""


class DaemonUnavailable(RuntimeError):
    """The client could not start or reach the daemon."""


class ServiceError(RuntimeError):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status
