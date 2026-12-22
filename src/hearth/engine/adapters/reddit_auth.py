"""Application-only OAuth for public Reddit data; tokens stay in memory."""

from __future__ import annotations

import asyncio
import hashlib
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING
from weakref import WeakKeyDictionary

from pydantic import BaseModel, Field, SecretStr

from hearth.engine.direct.client import DirectClient, _read_body
from hearth.ports import DispatchLease
from hearth.reading.request_budget import dispatch_trace, network_slot

if TYPE_CHECKING:
    from hearth.engine.adapters.fetch import FetchContext


class _Token(BaseModel):
    access_token: SecretStr
    token_type: str
    expires_in: float = Field(default=0, ge=0)


@dataclass(frozen=True)
class _CachedToken:
    credentials: bytes
    token: SecretStr
    expires_at: float


_tokens: WeakKeyDictionary[DirectClient, _CachedToken] = WeakKeyDictionary()
_locks: WeakKeyDictionary[DirectClient, asyncio.Lock] = WeakKeyDictionary()


async def application_token(ctx: FetchContext) -> str:
    credentials = ctx.settings.adapters.reddit
    if not credentials.client_id or not credentials.client_secret:
        raise ValueError("Reddit application credentials are not configured")
    fingerprint = hashlib.sha256(
        (credentials.client_id + "\0" + credentials.client_secret.get_secret_value()).encode()
    ).digest()
    async with _locks.setdefault(ctx.direct, asyncio.Lock()):
        cached = _tokens.get(ctx.direct)
        if cached and cached.credentials == fingerprint and cached.expires_at > time.monotonic():
            return cached.token.get_secret_value()
        token = await _request(ctx)
        _tokens[ctx.direct] = _CachedToken(
            fingerprint, token.access_token, time.monotonic() + max(0, token.expires_in - 10)
        )
        return token.access_token.get_secret_value()


async def _request(ctx: FetchContext) -> _Token:
    credentials = ctx.settings.adapters.reddit
    assert credentials.client_id and credentials.client_secret
    client_id, client_secret = credentials.client_id, credentials.client_secret.get_secret_value()
    endpoint = "https://www.reddit.com/api/v1/access_token"

    async def request(lease: DispatchLease) -> _Token:
        admission = await ctx.gate.allows(endpoint)
        if not admission.allowed:
            raise PermissionError(admission.reason or "Reddit token endpoint denied")
        lease.expect_reply()
        async with ctx.direct.client.stream(
            "POST",
            endpoint,
            data={"grant_type": "client_credentials"},
            auth=(client_id, client_secret),
            timeout=max(0.01, min(10, ctx.deadline - time.monotonic())),
            extensions={"trace": dispatch_trace(lease)},
        ) as response:
            lease.answered()
            await lease.acknowledge()
            ctx.direct.check_peer(response)
            response.raise_for_status()
            token = _Token.model_validate_json(await _read_body(response, 65536))
        if token.token_type.lower() != "bearer":
            raise ValueError("Unsupported Reddit token type")
        return token

    async with network_slot(ctx.gate, endpoint) as lease:
        admission = lease.admission
        if not admission.allowed:
            raise PermissionError(admission.reason or "Reddit token endpoint denied")
        return await request(lease)
