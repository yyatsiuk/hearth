"""GitHub API credential state shared by adapter reads, changes and the daemon's doctor check."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from typing import Literal
from urllib.parse import urlsplit

from pydantic import SecretStr

from hearth.config import GithubSettings
from hearth.fallback import credentials
from hearth.models import Frozen

Source = Literal["environment variable", "GitHub CLI", "macOS Keychain"]


def api_origin(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme == "https" and parts.netloc == "api.github.com"


class GitHubAuthStatus(Frozen):
    source: Source | None
    uses_token: bool

    @property
    def detail(self) -> str:
        if self.uses_token:
            return f"GitHub adapter and changes requests use a token from the {self.source}."
        if self.source is None:
            return "GitHub adapter and changes requests are anonymous."
        setting = "token_env" if self.source == "environment variable" else "credentials"
        return (
            f"GitHub adapter and changes requests are anonymous. [adapters.github] {setting} "
            f"({self.source}) could not be resolved."
        )


@dataclass(frozen=True, slots=True)
class GitHubToken:
    source: Source | None
    value: SecretStr | None

    @property
    def status(self) -> GitHubAuthStatus:
        return GitHubAuthStatus(source=self.source, uses_token=self.value is not None)

    def quota_message(self, headers: Mapping[str, str]) -> str:
        try:
            reset = datetime.fromtimestamp(int(headers["x-ratelimit-reset"]), UTC)
            when = reset.strftime(" until %H:%M UTC")
        except (KeyError, ValueError, OverflowError, OSError):
            when = ""
        reason = f"the GitHub API quota is used up{when}. "
        if self.source and not self.value:
            advice = self.status.detail
            if self.source == "environment variable":
                advice += " Set [adapters.github] credentials to use a stored token."
            return reason + advice
        if self.value:
            return (
                reason
                + f"The daemon has a token from the {self.source}. "
                + "Check [adapters.github] credentials or token_env."
            )
        return (
            reason
            + "Anonymous requests share 60 an hour. Set [adapters.github] credentials or token_env."
        )


class GitHubCredentials:
    def __init__(self, settings: GithubSettings) -> None:
        self._settings = settings
        self._token: GitHubToken | None = None
        self._lock = asyncio.Lock()

    async def get(self, *, rejected: GitHubToken | None = None) -> GitHubToken:
        async with self._lock:
            # Concurrent 401s from the same generation share one refresh, even if gh
            # returns the same string or another request has already replaced it.
            if self._token is None or self._token is rejected:
                self._token = await self._load()
            return self._token

    async def status(self) -> GitHubAuthStatus:
        # Recheck a failed lookup on demand after the user repairs it. Normal reads
        # share the failed lookup so a locked Keychain is not asked on every page.
        cached = self._token
        missing = cached if cached is not None and cached.value is None else None
        return (await self.get(rejected=missing)).status

    async def _load(self) -> GitHubToken:
        env = self._settings.token_env
        if env and (value := os.environ.get(env)):
            try:
                return GitHubToken("environment variable", credentials.validated_key(value))
            except ValueError:
                return GitHubToken("environment variable", None)
        if reference := self._settings.credentials:
            source: Source = "GitHub CLI" if reference == "gh-cli" else "macOS Keychain"
            return GitHubToken(source, await credentials.load_api_key(reference))
        return GitHubToken("environment variable" if env else None, None)


@lru_cache(maxsize=1)
def github_credentials(settings: GithubSettings) -> GitHubCredentials:
    """Keep only the active configuration's lookup in this daemon process."""
    return GitHubCredentials(settings)
