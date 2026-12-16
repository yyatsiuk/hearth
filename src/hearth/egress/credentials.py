"""Read only referenced proxy credentials; values never enter diagnostics."""

import asyncio
import json
import logging
import re

from pydantic import BaseModel, ConfigDict, SecretStr, ValidationInfo, field_validator

from hearth.config.egress import keychain_service
from hearth.system.spawn import NO_WINDOW

logger = logging.getLogger(__name__)


class ProxyCredentials(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)
    username: SecretStr
    password: SecretStr

    @field_validator("username", "password")
    @classmethod
    def protocol_value(cls, value: SecretStr, info: ValidationInfo) -> SecretStr:
        text = value.get_secret_value()
        if (
            not 0 < len(text) <= 255
            or any(not 33 <= ord(char) <= 126 for char in text)
            or (info.field_name == "username" and ":" in text)
        ):
            raise ValueError("Invalid proxy credential")
        return value


async def _output(service: str, *options: str, limit: int) -> bytes:
    process = await asyncio.create_subprocess_exec(
        "/usr/bin/security",
        "find-generic-password",
        "-s",
        service,
        *options,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        creationflags=NO_WINDOW,
    )
    try:
        assert process.stdout is not None
        async with asyncio.timeout(5):
            try:
                await process.stdout.readexactly(limit + 1)
            except asyncio.IncompleteReadError as exc:
                payload = exc.partial
            else:
                raise ValueError("Credential output exceeds size limit")
            if await process.wait() != 0:
                raise ValueError("Credential lookup failed")
        return payload
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


async def load_proxy_credentials(reference: str) -> ProxyCredentials | None:
    try:
        service = keychain_service(reference)
        metadata = (await _output(service, limit=65536)).decode("utf-8")
        accounts = re.findall(r'^\s*"acct"<blob>=("(?:[^"\\]|\\.)*")\s*$', metadata, re.M)
        if len(accounts) != 1:
            raise ValueError("Credential account unavailable")
        account = json.loads(accounts[0])
        password = (await _output(service, "-w", limit=4096)).decode("utf-8").rstrip("\r\n")
        return ProxyCredentials(username=SecretStr(account), password=SecretStr(password))
    except (OSError, ValueError, TimeoutError):
        logger.warning("Egress proxy credentials unavailable")
        return None
