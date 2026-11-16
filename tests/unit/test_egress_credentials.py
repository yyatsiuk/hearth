"""Proxy credentials are bounded, redacted Keychain values, never inline config."""

import asyncio

import pytest
from pydantic import SecretStr

from hearth.egress import credentials


class Process:
    def __init__(self, payload: bytes, *, hanging: bool = False, code: int = 0) -> None:
        self.stdout = asyncio.StreamReader()
        self.stdout.feed_data(payload)
        if not hanging:
            self.stdout.feed_eof()
        self.returncode = None if hanging else code
        self.killed = False

    def kill(self) -> None:
        self.killed, self.returncode = True, -9

    async def wait(self) -> int:
        return self.returncode or 0


async def test_keychain_account_and_password_are_loaded_without_exposing_values(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    calls = []
    outputs = iter([b'attributes:\n    "acct"<blob>="synthetic-user"\n', b"synthetic-pass\n"])

    async def create(*args, **kwargs):
        calls.append(args)
        return Process(next(outputs))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", create)
    result = await credentials.load_proxy_credentials("keychain:synthetic-service")
    assert result is not None
    assert result.username.get_secret_value() == "synthetic-user"
    assert result.password.get_secret_value() == "synthetic-pass"
    assert "synthetic-user" not in repr(result) + caplog.text
    assert "synthetic-pass" not in repr(result) + caplog.text
    assert len(calls) == 2 and calls[-1][-1] == "-w"
    assert all(call[:3] == ("/usr/bin/security", "find-generic-password", "-s") for call in calls)


@pytest.mark.parametrize(
    "username,password",
    [("synthetic:bad", "pass"), ("user", "bad\npass"), ("user", "ü"), ("user", "x" * 256)],
)
def test_credentials_reject_unsafe_protocol_values(username: str, password: str) -> None:
    with pytest.raises(ValueError):
        credentials.ProxyCredentials(username=SecretStr(username), password=SecretStr(password))


@pytest.mark.parametrize(
    "metadata,password",
    [
        (b"x" * (65536 + 1), b"synthetic-pass\n"),
        (b'"other"<blob>="synthetic-user"\n', b"synthetic-pass\n"),
        (b'"acct"<blob>="synthetic-user"\n', b"x" * 4097),
        (b'"acct"<blob>="synthetic-user"\n', b"synthetic\ninvalid\n"),
    ],
)
async def test_malformed_or_oversized_keychain_output_fails_without_secret_logs(
    metadata: bytes,
    password: bytes,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    outputs = iter([metadata, password])

    async def create(*args, **kwargs):
        return Process(next(outputs))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", create)
    assert await credentials.load_proxy_credentials("keychain:synthetic-service") is None
    assert "synthetic" not in caplog.text


async def test_cancelling_keychain_lookup_reaps_the_child(monkeypatch: pytest.MonkeyPatch) -> None:
    entered = asyncio.Event()
    process = Process(b"", hanging=True)

    async def create(*args, **kwargs):
        entered.set()
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", create)
    task = asyncio.create_task(credentials.load_proxy_credentials("keychain:synthetic-service"))
    # This bounded wait also makes a missing lookup implementation fail promptly.
    await asyncio.wait_for(entered.wait(), 0.2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert process.killed
