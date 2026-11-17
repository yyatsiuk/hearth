"""Validated SearXNG payloads and pure query/result normalisation."""

import logging
import re
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from hearth.models import SearchOptions, SearchResult
from hearth.policy import normalize_url

logger = logging.getLogger(__name__)
# Engines open a snippet with when they last saw the page ("4 days ago · ..."). It reads as
# the page's date (a 2023 paper was "4 days ago") and is stale once the response is cached.
_CRAWL_AGE = re.compile(
    r"^\s*(?:\d+|an?)\s+(?:second|minute|hour|day|week|month|year)s?\s+ago\s+[\u00b7\u2013\u2014|-]\s+",
    re.IGNORECASE,
)


class Payload(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")


class RawResult(Payload):
    title: str = ""
    url: str
    content: str = ""
    publishedDate: str | None = None
    engines: tuple[str, ...] = ()
    score: float | None = None

    @field_validator("title", "content", mode="before")
    @classmethod
    def null_text(cls, value: object) -> object:
        return "" if value is None else value


class SearchPayload(Payload):
    results: tuple[RawResult, ...] = ()
    unresponsive_engines: tuple[tuple[str, str], ...] = ()

    @field_validator("unresponsive_engines")
    @classmethod
    def rate_limits(cls, value: tuple[tuple[str, str], ...]) -> tuple[tuple[str, str], ...]:
        return tuple(
            (name, "rate-limited: " + reason)
            if any(
                marker in reason.lower() for marker in ("too many requests", "429", "rate limit")
            )
            else (name, reason)
            for name, reason in value
        )

    @field_validator("results", mode="before")
    @classmethod
    def valid_entries(cls, value: object) -> object:
        if not isinstance(value, (list, tuple)):
            return value
        results = []
        for item in value:
            try:
                results.append(RawResult.model_validate(item))
            except ValidationError:
                logger.warning({"operation": "diagnostic", "event": "search_invalid_result"})
        return tuple(results)


class ConfigEngine(Payload):
    name: str
    enabled: bool = True
    disabled: bool = False
    categories: tuple[str, ...] = ()


class ConfigPayload(Payload):
    engines: tuple[ConfigEngine, ...] = Field(default=())


def routed_options(query: str, options: SearchOptions, cjk_engines: str) -> SearchOptions:
    # These Unicode blocks cover Han (including extensions), Kana and Hangul.
    cjk = re.search(
        "[\u2e80-\u9fff\uf900-\ufaff\U00020000-\U000323af\uac00-\ud7af\u1100-\u11ff\u3130-\u318f\uff66-\uff9f]",
        query,
    )
    if cjk and cjk_engines and not options.engines:
        return options.model_copy(update={"engines": cjk_engines})
    return options


def on_site(url: str, site: str) -> bool:
    host, site = (urlsplit(url).hostname or "").lower(), site.lower().strip(".")
    return host == site or host.endswith("." + site)


def normalize_results(
    payload: SearchPayload, limit: int, site: str | None = None
) -> tuple[SearchResult, ...]:
    canonical: dict[str, SearchResult] = {}
    for raw in payload.results:
        try:
            url = normalize_url(raw.url)
        except (ValueError, UnicodeError):
            logger.warning({"operation": "diagnostic", "event": "search_invalid_url"})
            continue
        # Some engines (Bing) ignore site:, so the restriction is enforced here.
        if site and not on_site(url, site):
            continue
        result = SearchResult(
            title=raw.title,
            url=url,
            snippet=_CRAWL_AGE.sub("", raw.content),
            published=raw.publishedDate,
            engines=tuple(sorted(set(raw.engines))),
            score=raw.score,
        )
        previous = canonical.get(url)
        if previous:
            best = result if (result.score or 0) > (previous.score or 0) else previous
            result = best.model_copy(
                update={"engines": tuple(sorted(set(previous.engines + result.engines)))}
            )
        canonical[url] = result
    return tuple(sorted(canonical.values(), key=lambda r: r.score or 0, reverse=True)[:limit])
