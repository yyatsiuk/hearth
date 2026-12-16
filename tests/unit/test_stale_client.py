"""A client that outlived an update must never stop a healthy daemon.

On 2026-11-18 an update changed the policy fingerprint. Every MCP server that was already
running kept its old code, disagreed with the daemon for that reason alone, and stopped it
on each call. Two guards: the daemon decides whether a stop request is entitled, and a
client whose code is older than the installed code lets the installed code decide.
"""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import ExitStack, asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from hearth import __version__
from hearth.config import PolicySettings, Settings
from hearth.daemon import app as app_module
from hearth.daemon import lifecycle, stale
from hearth.daemon.build import build_id
from hearth.daemon.stopping import (
    BUILD_HEADER,
    IDENTITY_HEADER,
    POLICY_HEADER,
    REFUSED_HEADER,
    STOP_HEADER,
    Presented,
    identity_token,
    stop_reason,
)
from hearth.tools.requests import Health
from tests.support.fake_engine import FakeEngine
from tests.support.home_owner import running_daemon

DAEMON = Presented(build="new", policy_hash="p", identity="i")


@pytest.mark.parametrize("cancelled", [False, True], ids=["timeout", "cancel"])
async def test_unfinished_verifier_is_killed_and_reaped(
    monkeypatch: pytest.MonkeyPatch, *, cancelled: bool
) -> None:
    started, killed = asyncio.Event(), asyncio.Event()

    async def communicate(_input: bytes | None = None) -> tuple[bytes, None]:
        started.set()
        await killed.wait()
        return b"", None

    child = Mock(
        returncode=None,
        communicate=communicate,
        kill=Mock(side_effect=killed.set),
        wait=AsyncMock(),
    )
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=child))
    task = asyncio.create_task(stale.ask_installed_code())
    await started.wait()
    if cancelled:
        task.cancel()
    else:
        # Let the real wait_for expire once its verifier is collecting output.
        loop = asyncio.get_running_loop()
        now = loop.time
        monkeypatch.setattr(loop, "time", lambda: now() + stale.ASK_TIMEOUT_S + 1)
    with pytest.raises(
        asyncio.CancelledError if cancelled else stale.Unanswered,
        match=None if cancelled else "TimeoutError",
    ):
        await task
    child.kill.assert_called_once()
    child.wait.assert_awaited_once()


@pytest.mark.parametrize("during_spawn", [False, True], ids=["collect", "spawn"])
async def test_repeated_cancellation_finishes_verifier_cleanup(
    monkeypatch: pytest.MonkeyPatch, *, during_spawn: bool
) -> None:
    starting, spawned, collecting = asyncio.Event(), asyncio.Event(), asyncio.Event()
    killed, reaping, release, reaped = (
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Event(),
    )

    async def communicate(_input: bytes | None = None) -> tuple[bytes, None]:
        collecting.set()
        await killed.wait()
        return b"", None

    async def wait() -> None:
        reaping.set()
        await release.wait()
        reaped.set()

    child = Mock(returncode=None, communicate=communicate, kill=killed.set, wait=wait)

    async def spawn(*args: object, **kw: object) -> Mock:
        starting.set()
        await spawned.wait()
        return child

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    task = asyncio.create_task(stale.ask_installed_code())
    await starting.wait()
    if during_spawn:
        task.cancel()
    spawned.set()
    if not during_spawn:
        await collecting.wait()
        task.cancel()
    # If cancellation discarded the spawn, the caller can already have exited.
    task.add_done_callback(lambda _: reaping.set())
    await reaping.wait()
    task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert killed.is_set() and reaped.is_set()


def reason(
    intent: str | None = "replace",
    requester: Presented | None = None,
    installed: str = "new",
    policy_error: str | None = None,
) -> str | None:
    return stop_reason(
        intent=intent,
        requester=requester,
        daemon=DAEMON,
        installed_build=installed,
        policy_error=policy_error,
    )


def test_daemon_keeps_serving_when_an_older_client_asks_it_to_stop() -> None:
    # What every client sent before this guard existed: a bare request.
    assert reason(intent=None) is None
    # A client that says which code it runs, and that code is not the daemon's.
    assert reason(requester=Presented("old", "other", "i")) is None
    # The daemon's own code and the same configuration: nothing to replace.
    assert reason(requester=DAEMON) is None


def test_daemon_stops_for_the_person_an_update_or_another_configuration() -> None:
    assert reason(intent="user")
    assert reason(intent=None, installed="newer")  # the daemon itself is out of date
    assert reason(intent=None, policy_error="unreadable policy")
    assert reason(requester=Presented("new", "other", "i"))
    assert reason(requester=Presented("new", "p", "other files"))


@asynccontextmanager
async def daemon(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, stops: list[str]
) -> AsyncIterator[tuple[httpx.AsyncClient, Settings]]:
    settings = Settings(policy_defaults=PolicySettings(allow_private_hosts=True))
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path / "runtime"))
    monkeypatch.setattr(app_module, "create_engine", lambda *args, **kwargs: FakeEngine())
    monkeypatch.setattr(app_module, "configure_logging", lambda *args: logging.getLogger("test"))
    service = app_module.Service(settings)
    monkeypatch.setattr(app_module, "Service", lambda _: service)
    app = app_module.create_app(settings, lambda: stops.append("stopped"))
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://hearth"
        ) as client:
            yield client, settings
    finally:
        await service.close()


async def test_stop_request_of_an_older_client_is_refused_and_named(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    stops: list[str] = []
    async with daemon(monkeypatch, tmp_path, stops) as (client, _):
        bare = await client.post("/v1/shutdown")
        assert bare.status_code == 409 and bare.headers[REFUSED_HEADER] == "1"
        older = await client.post(
            "/v1/shutdown",
            headers={STOP_HEADER: "replace", BUILD_HEADER: "older", POLICY_HEADER: "other"},
        )
        assert older.status_code == 409
        assert not stops
        assert (await client.get("/v1/health")).status_code == 200


async def test_stop_request_of_the_person_or_a_current_client_is_honoured(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    stops: list[str] = []
    async with daemon(monkeypatch, tmp_path, stops) as (client, settings):
        assert (await client.post("/v1/shutdown", headers={STOP_HEADER: "user"})).is_success
        current = {
            STOP_HEADER: "replace",
            BUILD_HEADER: build_id(),
            POLICY_HEADER: "another configuration",
            IDENTITY_HEADER: identity_token(settings.policy_identity),
        }
        assert (await client.post("/v1/shutdown", headers=current)).is_success
        assert stops == ["stopped", "stopped"]


def health(build: str, policy_hash: str) -> Health:
    return Health(version=__version__, build_id=build, pid=7).model_copy(
        update={"policy_hash": policy_hash}
    )


@pytest.fixture
def outlived_an_update(monkeypatch: pytest.MonkeyPatch) -> None:
    """This process holds older code than the installed one, and no daemon may be touched."""
    monkeypatch.setattr(lifecycle, "LOADED_BUILD", "old")
    monkeypatch.setattr(lifecycle, "build_id", lambda: "new")
    stale.forget()

    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("a client that outlived an update touched the daemon itself")

    for name in ("stop_daemon", "replace_daemon", "_spawn", "_cleanup_failed_start"):
        monkeypatch.setattr(lifecycle, name, forbidden)


async def test_client_that_outlived_an_update_lets_the_installed_code_decide(
    monkeypatch: pytest.MonkeyPatch, outlived_an_update: None
) -> None:
    # The daemon runs the installed code; this client's own settings code would compute
    # another fingerprint for the same configuration.
    asked: list[str] = []

    async def installed_code() -> stale.Answer:
        asked.append("asked")
        return stale.Answer(build="new", policy_hash="fingerprint by the installed code")

    async def probe() -> Health:
        return health("new", "fingerprint by the installed code")

    monkeypatch.setattr(stale, "ask_installed_code", installed_code)
    monkeypatch.setattr(lifecycle, "probe_health", probe)
    assert (await lifecycle.ensure_running()).pid == 7
    assert await lifecycle.presented_policy_hash() == "fingerprint by the installed code"
    # The answer is remembered while the installed code and this client's files stay put.
    await lifecycle.ensure_running()
    assert asked == ["asked"]


async def test_client_that_cannot_read_a_newer_config_asks_every_time(
    monkeypatch: pytest.MonkeyPatch, outlived_an_update: None
) -> None:
    # Older settings code may reject a config file written for the installed code. Such a
    # client cannot notice an edit of its files, so it does not rely on an earlier answer.
    asked: list[str] = []

    async def installed_code() -> stale.Answer:
        asked.append("asked")
        return stale.Answer(build="new", policy_hash="f")

    async def probe() -> Health:
        return health("new", "f")

    monkeypatch.setattr(stale, "_own_files", lambda: None)
    monkeypatch.setattr(stale, "ask_installed_code", installed_code)
    monkeypatch.setattr(lifecycle, "probe_health", probe)
    await lifecycle.ensure_running()
    assert await lifecycle.presented_policy_hash() == "f"
    await lifecycle.ensure_running()
    assert asked == ["asked", "asked"]


async def test_client_that_cannot_follow_an_update_fails_by_itself(
    monkeypatch: pytest.MonkeyPatch, outlived_an_update: None, caplog: pytest.LogCaptureFixture
) -> None:
    async def installed_code() -> stale.Answer:
        raise stale.Unanswered("private diagnostic") from TimeoutError("private filename")

    async def probe() -> Health:
        return health("new", "anything")

    monkeypatch.setattr(stale, "ask_installed_code", installed_code)
    monkeypatch.setattr(lifecycle, "probe_health", probe)
    with pytest.raises(lifecycle.SessionOutdated, match="Reconnect hearth"):
        await lifecycle.ensure_running()
    assert caplog.records[-1].msg["reason"] == "TimeoutError"


async def test_current_client_proves_its_code_when_it_replaces_the_daemon(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    layout = lifecycle.paths()
    layout.socket.parent.mkdir(parents=True)
    layout.socket.touch()
    sent: list[dict[str, str]] = []

    async def probe(*args: object) -> Health:
        return health("b", "the daemon's")

    async def post(*args: object, headers: dict[str, str], **kwargs: object) -> httpx.Response:
        sent.append(headers)
        layout.socket.unlink()
        daemon.close()
        return httpx.Response(200, request=httpx.Request("POST", "http://hearth/v1/shutdown"))

    monkeypatch.setattr(lifecycle, "probe_health", probe)
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    mine = Presented(build="b", policy_hash="mine", identity="files")
    with ExitStack() as daemon:
        daemon.enter_context(running_daemon())
        assert await lifecycle.replace_daemon(expected_pid=7, presented=mine)
    assert sent == [
        {
            STOP_HEADER: "replace",
            BUILD_HEADER: "b",
            POLICY_HEADER: "mine",
            IDENTITY_HEADER: "files",
        }
    ]
    layout.socket.touch()
    with ExitStack() as daemon:
        daemon.enter_context(running_daemon())
        assert await lifecycle.stop_daemon()
    assert sent[-1] == {STOP_HEADER: "user"}


def test_health_answer_keeps_its_fields() -> None:
    """Clients reject a health answer with a field they do not know.

    A client started before an update parses the answer with its old model, so a new field
    cuts every running client off from the daemon. Put new information elsewhere.
    """
    assert sorted(Health.model_fields) == [
        "build_id",
        "pid",
        "policy_error",
        "policy_hash",
        "policy_identity",
        "policy_rules",
        "version",
    ]
