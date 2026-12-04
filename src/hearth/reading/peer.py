"""Read the local peer identity attached to an ASGI request."""

from starlette.requests import Request

PEER_PID = "hearth.peer_pid"


def peer_identity(request: Request) -> tuple[int | None, float]:
    return request.scope.get(PEER_PID), request.scope.get("hearth.connected_at", 0.0)
