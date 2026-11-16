"""Opt-in provider configuration; credentials are references, never inline values."""

import ipaddress
import re
from urllib.parse import urlsplit

from pydantic import ConfigDict, Field, StrictBool, field_validator

from hearth.models import Frozen


class FirecrawlSettings(Frozen):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)
    enabled: StrictBool = False
    credentials: str = "firecrawl-cli"
    monthly_credit_cap: int = Field(default=200, ge=0, strict=True)
    # A trusted endpoint override permits self-hosting and the local product fixture.
    api_url: str = "https://api.firecrawl.dev/v2/scrape"

    @field_validator("credentials")
    @classmethod
    def credential_reference(cls, value: str) -> str:
        if not re.fullmatch(
            r"firecrawl-cli|env:[A-Za-z_][A-Za-z0-9_]*|keychain:[^\x00-\x20\x7f]{1,200}", value
        ):
            raise ValueError("Use firecrawl-cli, env:NAME or keychain:SERVICE")
        return value

    @field_validator("api_url")
    @classmethod
    def endpoint(cls, value: str) -> str:
        parts = urlsplit(value)
        if (
            parts.scheme not in {"http", "https"}
            or not parts.hostname
            or parts.username is not None
            or parts.password is not None
            or parts.query
            or parts.fragment
            or "\\" in value
            or any(ord(char) <= 32 or ord(char) == 127 for char in value)
        ):
            raise ValueError("Use an HTTP(S) API endpoint without credentials, query or fragment")
        _ = parts.port
        if parts.scheme == "http":
            try:
                loopback = ipaddress.ip_address(parts.hostname).is_loopback
            except ValueError:
                loopback = False
            if not loopback:
                raise ValueError("Remote API endpoints require HTTPS")
        return value


class FallbackSettings(Frozen):
    firecrawl: FirecrawlSettings = FirecrawlSettings()
