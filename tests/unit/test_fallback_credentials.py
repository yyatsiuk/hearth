"""Credential references use synthetic sources and never expose values in diagnostics."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from hearth.config import credentials
from hearth.config.credentials import load_api_key
from tests.support.platform import WINDOWS


async def test_cli_reference_reads_exact_documented_path_and_field(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    credential = tmp_path / "Library/Application Support/firecrawl-cli/credentials.json"
    credential.parent.mkdir(parents=True)
    credential.write_text(
        json.dumps({"apiKey": "synthetic-cli-key", "unused": "ignored"}), encoding="utf-8"
    )
    key = await load_api_key("firecrawl-cli")
    assert key is not None and key.get_secret_value() == "synthetic-cli-key"
    assert "synthetic-cli-key" not in repr(key)


@pytest.mark.parametrize(
    "body",
    [
        "not-json",
        '{"apiKey":123}',
        '{"token":"synthetic-key"}',
        '{"apiKey":""}',
        '{"apiKey":"bad\\nkey"}',
        "x" * 70000,
    ],
)
async def test_cli_invalid_or_oversize_files_fail_without_secret_logs(
    body: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    credential = tmp_path / "Library/Application Support/firecrawl-cli/credentials.json"
    credential.parent.mkdir(parents=True)
    credential.write_text(body, encoding="utf-8")
    assert await load_api_key("firecrawl-cli") is None
    assert body not in caplog.text
    assert "synthetic-key" not in caplog.text


async def test_environment_reference_is_strict_and_redacted(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("HEARTH_SYNTHETIC_KEY", "synthetic-env-key")
    key = await load_api_key("env:HEARTH_SYNTHETIC_KEY")
    assert key is not None and key.get_secret_value() == "synthetic-env-key"
    for reference in ("env:", "env:NAME WITH SPACES", "unknown:synthetic-env-key"):
        assert await load_api_key(reference) is None
    monkeypatch.setenv("HEARTH_SYNTHETIC_KEY", "synthetic-env-key\ninvalid")
    assert await load_api_key("env:HEARTH_SYNTHETIC_KEY") is None
    assert "synthetic-env-key" not in caplog.text


async def test_keychain_uses_argument_array_and_hides_failure_output(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    calls: list[tuple[str, ...]] = []

    async def subprocess(*args: str, **kwargs: object) -> object:
        calls.append(args)
        stdout = asyncio.StreamReader()
        stdout.feed_data(b"synthetic-keychain-key\n")
        stdout.feed_eof()

        async def wait() -> int:
            return 0

        return SimpleNamespace(stdout=stdout, returncode=0, wait=wait)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", subprocess)
    key = await load_api_key("keychain:synthetic-service")
    assert key is not None and key.get_secret_value() == "synthetic-keychain-key"
    assert calls == [
        ("/usr/bin/security", "find-generic-password", "-s", "synthetic-service", "-w")
    ]
    assert "synthetic-keychain-key" not in caplog.text


@pytest.mark.parametrize("output,exit_code", [(b"synthetic-keychain-secret", 1), (b"x" * 10000, 0)])
async def test_keychain_rejects_failures_and_caps_output(
    output: bytes,
    exit_code: int,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    killed: list[bool] = []

    async def subprocess(*args: str, **kwargs: object) -> object:
        assert kwargs["stderr"] == asyncio.subprocess.DEVNULL
        stdout = asyncio.StreamReader()
        stdout.feed_data(output)
        stdout.feed_eof()
        process = SimpleNamespace(stdout=stdout, returncode=None)

        async def wait() -> int:
            process.returncode = exit_code
            return exit_code

        def kill() -> None:
            killed.append(True)
            process.returncode = -9

        process.wait, process.kill = wait, kill
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", subprocess)
    assert await load_api_key("keychain:synthetic-service") is None
    assert bool(killed) == (len(output) > 4096)
    assert "synthetic-keychain-secret" not in caplog.text


async def test_keychain_timeout_reaps_process(monkeypatch: pytest.MonkeyPatch) -> None:
    stopped = asyncio.Event()

    async def subprocess(*args: str, **kwargs: object) -> object:
        process = SimpleNamespace(stdout=asyncio.StreamReader(), returncode=None)

        async def wait() -> int:
            await stopped.wait()
            return -9

        def kill() -> None:
            process.returncode = -9
            stopped.set()

        process.wait, process.kill = wait, kill
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", subprocess)
    monkeypatch.setattr(credentials, "_COMMAND_TIMEOUT_S", 0.01)
    assert await load_api_key("keychain:synthetic-service") is None
    assert stopped.is_set()


@pytest.mark.parametrize("key", ["synthetic-key-é", "synthetic-key-\x7f"])
async def test_non_ascii_and_del_keys_are_rejected_before_http_header_encoding(
    key: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("HEARTH_SYNTHETIC_KEY", key)
    assert await load_api_key("env:HEARTH_SYNTHETIC_KEY") is None
    assert key not in caplog.text


async def test_github_cli_runs_fixed_command_with_desktop_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    folders = [tmp_path, "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin"]
    if WINDOWS:
        monkeypatch.setenv("PROGRAMFILES", str(tmp_path / "x86"))
        monkeypatch.setenv("PROGRAMW6432", str(tmp_path / "x64"))
        folders = [tmp_path, tmp_path / "x86/GitHub CLI", tmp_path / "x64/GitHub CLI"]
    expected = [str(Path(folder) / "gh") for folder in folders]
    checked: list[str] = []

    def which(candidate: str) -> str | None:
        checked.append(candidate)
        return candidate if candidate == expected[2] else None

    async def subprocess(*args: str, **kwargs: object) -> object:
        assert args == (expected[2], "auth", "token", "--hostname", "github.com")
        assert kwargs["stderr"] == kwargs["stdin"] == asyncio.subprocess.DEVNULL
        stdout = asyncio.StreamReader()
        stdout.feed_data(b"obviously-invented-for-tests\n")
        stdout.feed_eof()

        async def wait() -> int:
            return 0

        return SimpleNamespace(stdout=stdout, returncode=0, wait=wait)

    monkeypatch.setattr("shutil.which", which)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", subprocess)
    key = await load_api_key("gh-cli")
    assert key and key.get_secret_value() == "obviously-invented-for-tests"
    assert checked == expected[:3]


def test_the_github_cli_on_path_is_found_by_its_real_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    program = tmp_path / ("gh.exe" if WINDOWS else "gh")
    program.touch(mode=0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    assert Path(credentials._gh_executable()).samefile(program)
