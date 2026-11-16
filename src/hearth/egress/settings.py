"""Validated, non-secret descriptions of fixed egress routes."""

import re
from typing import Annotated
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

RouteName = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")]


def keychain_service(reference: str) -> str:
    if not re.fullmatch(r"keychain:[^\x00-\x20\x7f]{1,256}", reference):
        raise ValueError("Use a keychain:SERVICE credential reference")
    return reference.removeprefix("keychain:")


class EgressRouteSettings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)
    proxy: str
    credentials: str | None = None

    @field_validator("proxy")
    @classmethod
    def proxy_endpoint(cls, value: str) -> str:
        parts = urlsplit(value)
        if (
            parts.scheme not in {"http", "https", "socks5"}
            or not parts.hostname
            or parts.username is not None
            or parts.password is not None
            or parts.path not in {"", "/"}
            or parts.query
            or parts.fragment
            or parts.port == 0
            or "\\" in value
            or any(ord(char) <= 32 or ord(char) == 127 for char in value)
        ):
            raise ValueError("Use an HTTP, HTTPS or SOCKS5 proxy endpoint without credentials")
        return value.rstrip("/")

    @field_validator("credentials")
    @classmethod
    def credential_reference(cls, value: str | None) -> str | None:
        if value is not None:
            keychain_service(value)
        return value


class RoutingSettings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)
    scrape: RouteName = "direct"
    batch: RouteName = "direct"
    crawl: RouteName = "direct"
    eval: RouteName = "direct"
