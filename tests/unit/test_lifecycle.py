import httpx
import pytest

from hearth.daemon.lifecycle import _no_listener, probe_health
from hearth.tools.service_errors import DaemonUnavailable


async def test_health_timeout_is_not_a_stale_socket(monkeypatch: pytest.MonkeyPatch) -> None:
    async def timeout(*args: object, **kwargs: object) -> httpx.Response:
        raise httpx.ReadTimeout("The listener accepted the connection but is busy")

    monkeypatch.setattr(httpx.AsyncClient, "get", timeout)
    with pytest.raises(DaemonUnavailable, match="health"):
        await probe_health()


def test_listener_absence_survives_httpx_exception_context() -> None:
    original = FileNotFoundError(2, "No such file or directory")
    wrapped = httpx.ConnectError(original)
    wrapped.__context__ = original
    assert _no_listener(wrapped)
    denied = PermissionError(13, "Permission denied")
    wrapped.__context__ = denied
    assert not _no_listener(wrapped)
