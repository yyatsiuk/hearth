"""Keenable (keenable.ai), a hosted search index: the engine a normal search asks first.

SearXNG's generic `json_engine` cannot send this request: it puts the query into a JSON body
without escaping it, and it would need the key written into its settings file. So hearth asks
Keenable itself. The answer is one more engine list; `primary.py` says when it stands alone.
"""

import logging
import os
from typing import Any

import httpx

from hearth.config import KEENABLE_ENGINE
from hearth.egress.http import BoundedTransport
from hearth.models import SearchOptions
from hearth.search.forms import EngineOutcome
from hearth.search.parsing import Payload, SearchPayload, field_filters
from hearth.search.previews import clean
from hearth.search.resting import Resting

logger = logging.getLogger(__package__)
KEY_VARIABLE = "KEENABLE_API_KEY"
_BASE_URL = "https://api.keenable.ai"
_TIMEOUT_S = 4.0  # SearXNG's own limit for one engine request (searxng/settings.yml)
# More than a reply shows (previews.py), so that a cut is seen and marked.
_SNIPPET_CHARS = 3000
_WINDOWS = {"day": "1d", "week": "7d", "month": "30d", "year": "1y"}
_DEFAULT_WAIT_S = 60.0
_LONGEST_WAIT_S = 86_400.0  # against a broken header; the keyless limit is hourly
_BUDGET_WAIT_S = 6 * 3600.0
# "suspended" keeps hearth from asking the second form of a search, and from counting a strike.
_RATE_LIMITED = "suspended: rate limit (HTTP 429)"
_OUT_OF_BUDGET = "suspended: monthly keyless budget used up (HTTP 429)"
_RESTING = "suspended: hearth is resting it after a rate limit or repeated failures"


class _Reply(Payload):
    results: tuple[dict[str, Any], ...]


def _network() -> httpx.AsyncBaseTransport:
    """The way out to Keenable; tests replace it (tests/conftest.py)."""
    return httpx.AsyncHTTPTransport(trust_env=False)


class Keenable:
    def __init__(
        self, resting: Resting, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._resting = resting
        self._http = httpx.AsyncClient(
            base_url=_BASE_URL,
            timeout=_TIMEOUT_S,
            transport=BoundedTransport(transport or _network()),
            follow_redirects=False,
            trust_env=False,
        )

    async def close(self) -> None:
        await self._http.aclose()

    async def ask(
        self, query: str, options: SearchOptions, *, windowed: bool = True
    ) -> EngineOutcome:
        if self._resting.holds(KEENABLE_ENGINE):
            return EngineOutcome(KEENABLE_ENGINE, reason=_RESTING)
        key = os.environ.get(KEY_VARIABLE, "").strip()
        if any(not 33 <= ord(char) <= 126 for char in key):
            return _failed(f"{KEY_VARIABLE} is not a usable key; nothing was sent")
        outcome = await self._send(key, _body(query, options, windowed=windowed))
        # Failures in a row rest it; an empty list here says nothing about that.
        self._resting.heard({KEENABLE_ENGINE: query}, (outcome,), narrowed=True)
        return outcome

    async def _send(self, key: str, body: dict[str, object]) -> EngineOutcome:
        headers = {"X-API-Key": key} if key else {"X-Keenable-Title": "hearth"}
        path = "/v1/search" if key else "/v1/search/public"
        try:
            response = await self._http.post(path, json=body, headers=headers)
            if response.status_code == httpx.codes.TOO_MANY_REQUESTS:
                return self._limited(response)
            if not response.is_success:
                return _failed(f"HTTP {response.status_code}")
            payload = _payload(response)
        except httpx.TransportError as exc:
            return _failed(type(exc).__name__, connection=True)
        except (httpx.HTTPError, ValueError) as exc:
            return _failed(type(exc).__name__)
        self._resting.answered(KEENABLE_ENGINE)
        return EngineOutcome(KEENABLE_ENGINE, payload)

    def _limited(self, response: httpx.Response) -> EngineOutcome:
        # Keyless, some sites answer 429 for want of a key: no wait would help.
        if "public_domain_requires_api_key" in response.text:
            return _failed("this site needs a Keenable API key (HTTP 429)")
        if "keyless_monthly_budget_exhausted" in response.text:
            self._resting.rest(KEENABLE_ENGINE, _BUDGET_WAIT_S, probe=True)
            return _failed(_OUT_OF_BUDGET)
        try:
            wait = float(response.headers.get("Retry-After", ""))
        except ValueError:
            wait = _DEFAULT_WAIT_S
        self._resting.rest(KEENABLE_ENGINE, max(0.0, min(wait, _LONGEST_WAIT_S)))
        return _failed(_RATE_LIMITED)


def _body(query: str, options: SearchOptions, *, windowed: bool) -> dict[str, object]:
    words, site, excluded = field_filters(query, options.site)
    body: dict[str, object] = {
        "query": words,
        "max_results": min(max(options.max_results, 10), 50),
        "snippet_max_length": _SNIPPET_CHARS,
    }
    if site:
        body["site"] = site
    if excluded:
        body["exclude_domains"] = list(excluded)
    if windowed and options.time_range:
        body["published_after"] = _WINDOWS[options.time_range]
    return body


def _payload(response: httpx.Response) -> SearchPayload:
    rows = _Reply.model_validate(response.json()).results
    return SearchPayload.model_validate(
        {
            "results": [
                {
                    "url": row.get("url"),
                    "title": clean(str(row.get("title") or "")),
                    "content": clean(str(row.get("snippet") or "")[:_SNIPPET_CHARS]),
                    "publishedDate": row.get("published_at"),
                    "engines": [KEENABLE_ENGINE],
                    "positions": [place],
                }
                for place, row in enumerate(rows, start=1)
            ]
        }
    )


def _failed(reason: str, *, connection: bool = False) -> EngineOutcome:
    logger.warning(
        {
            "operation": "diagnostic",
            "event": "search_backend_failed",
            "engine": KEENABLE_ENGINE,
            "reason": reason,
        }
    )
    return EngineOutcome(KEENABLE_ENGINE, reason=reason, connection_failed=connection)
