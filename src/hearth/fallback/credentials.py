"""Load referenced provider credentials without exposing their values."""

import asyncio
import logging
import os
import re
from pathlib import Path

from pydantic import BaseModel, ConfigDict, SecretStr

logger = logging.getLogger(__name__)
_FILE_LIMIT = 64 * 1024
_KEY_LIMIT = 4096
_KEYCHAIN_TIMEOUT_S = 5


class _CliCredentials(BaseModel):
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)
    apiKey: SecretStr


def _validated(value: str) -> SecretStr:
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
    return _validated(_CliCredentials.model_validate_json(payload).apiKey.get_secret_value())


async def _keychain_key(service: str) -> SecretStr:
    process = await asyncio.create_subprocess_exec(
        "/usr/bin/security",
        "find-generic-password",
        "-s",
        service,
        "-w",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        assert process.stdout is not None
        async with asyncio.timeout(_KEYCHAIN_TIMEOUT_S):
            try:
                await process.stdout.readexactly(_KEY_LIMIT + 2)
            except asyncio.IncompleteReadError as exc:
                payload = exc.partial
            else:
                raise ValueError("Credential output exceeds size limit")
            if await process.wait() != 0:
                raise ValueError("Credential lookup failed")
        return _validated(payload.decode("utf-8"))
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


async def load_api_key(reference: str) -> SecretStr | None:
    try:
        if reference == "firecrawl-cli":
            return await asyncio.to_thread(_cli_key)
        kind, separator, name = reference.partition(":")
        if kind == "env" and separator and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            return _validated(os.environ.get(name, ""))
        if (
            kind == "keychain"
            and separator
            and 0 < len(name) <= 256
            and not any(ord(char) < 32 or ord(char) == 127 for char in name)
        ):
            return await _keychain_key(name)
        raise ValueError("Invalid credential reference")
    except (OSError, ValueError, TimeoutError):
        # Exception text may contain credential JSON, reference values, or subprocess output.
        logger.warning("Fallback provider credential unavailable")
        return None
