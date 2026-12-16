"""Load referenced provider credentials without exposing their values."""

import asyncio
import logging
import os
import re
import shutil
import sys
from pathlib import Path

from pydantic import BaseModel, ConfigDict, SecretStr

from hearth.system.programs import program_folders
from hearth.system.spawn import NO_WINDOW

logger = logging.getLogger("hearth.fallback.credentials")
_FILE_LIMIT = 64 * 1024
_KEY_LIMIT = 4096
_COMMAND_TIMEOUT_S = 5


class _CliCredentials(BaseModel):
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)
    apiKey: SecretStr


def validated_key(value: str) -> SecretStr:
    value = value.strip()
    if not value or len(value) > _KEY_LIMIT or any(not 33 <= ord(char) <= 126 for char in value):
        raise ValueError("Invalid provider credential")
    return SecretStr(value)


def _cli_key() -> SecretStr:
    path = Path.home() / "Library/Application Support/firecrawl-cli/credentials.json"
    with path.open("rb") as source:
        payload = source.read(_FILE_LIMIT + 1)
    if len(payload) > _FILE_LIMIT:
        raise ValueError("Credential file exceeds size limit")
    return validated_key(_CliCredentials.model_validate_json(payload).apiKey.get_secret_value())


def _gh_directories() -> list[str]:
    if sys.platform == "win32":
        # The GitHub CLI installer puts gh.exe here and adds it to PATH, which a daemon
        # started before the install does not have.
        return [str(folder / "GitHub CLI") for folder in program_folders(os.environ)]
    return ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin"]


def _gh_executable() -> str:
    # Desktop daemons often lack Homebrew on PATH. Never search a relative PATH entry.
    directories = [p for p in os.get_exec_path() if Path(p).is_absolute()]
    for directory in dict.fromkeys([*directories, *_gh_directories()]):
        if executable := shutil.which(str(Path(directory) / "gh")):
            return executable
    raise ValueError("GitHub CLI unavailable")


async def _command_key(*command: str) -> SecretStr:
    process = await asyncio.create_subprocess_exec(
        *command,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        creationflags=NO_WINDOW,
    )
    try:
        assert process.stdout is not None
        async with asyncio.timeout(_COMMAND_TIMEOUT_S):
            try:
                await process.stdout.readexactly(_KEY_LIMIT + 2)
            except asyncio.IncompleteReadError as exc:
                payload = exc.partial
            else:
                raise ValueError("Credential output exceeds size limit")
            if await process.wait() != 0:
                raise ValueError("Credential lookup failed")
        return validated_key(payload.decode("utf-8"))
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


async def load_api_key(reference: str) -> SecretStr | None:
    try:
        if reference == "firecrawl-cli":
            return await asyncio.to_thread(_cli_key)
        if reference == "gh-cli":
            return await _command_key(_gh_executable(), "auth", "token", "--hostname", "github.com")
        kind, separator, name = reference.partition(":")
        if kind == "env" and separator and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            return validated_key(os.environ.get(name, ""))
        if (
            kind == "keychain"
            and separator
            and 0 < len(name) <= 256
            and not any(ord(char) < 32 or ord(char) == 127 for char in name)
        ):
            return await _command_key(
                "/usr/bin/security", "find-generic-password", "-s", name, "-w"
            )
        raise ValueError("Invalid credential reference")
    except (OSError, ValueError, TimeoutError):
        # Exception text may contain credential JSON, reference values, or subprocess output.
        logger.warning("Provider credential unavailable")
        return None
