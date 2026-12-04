"""Validated SearXNG payloads and pure query routing and rewriting."""

import logging
import re
from contextlib import suppress
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from hearth.models import SearchOptions, SearchResult
from hearth.search.snippet_parts import topic_snippet
from hearth.text.words import STOP, ascii_words, fold, script_words, unspaced

logger = logging.getLogger(__name__)
# SearXNG's duckduckgo web fails on quotes and word: forms (2026-11-17: 0 of 75 answered).
PLAIN_WORDS_ENGINE = "duckduckgo web"
# Shown on that engine's health line when it answered a rewritten query.
PLAIN_WORDS_NOTE = "asked for the plain words"
_SYNTAX = re.compile(r'"|\w:')
_OPERATORS = re.compile(r"\b(?:site|inurl|intitle|filetype|ext):", re.IGNORECASE)
# Standalone `site:HOST` outside quotes; rejects `-site:` exclusions and `website:`.
_SITE_OP = re.compile(r"(?:^|[\s(])site:([^\s\"')]+)", re.IGNORECASE)
# Short grammatical words left after the length cutoff (English and the measured queries).
_SITE_STOP = STOP | {
    "aux", "but", "can", "das", "den", "der", "des", "die", "did", "ein", "est", "has",
    "its", "les", "par", "pas", "per", "que", "qui", "une", "und", "was", "wer", "who", "wie",
}  # fmt: skip
_QUOTED = re.compile(r'"[^"]*"')


class Payload(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")


class RawResult(Payload):
    title: str = ""
    url: str
    content: str = ""
    publishedDate: str | None = None
    engines: tuple[str, ...] = ()
    # SearXNG's 1-based place of this result in each engine list that contained it.
    positions: tuple[int, ...] = ()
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
    # SearXNG skips, without a word, an engine that lacks this when a request carries a
    # time range (searxng/searxng#6957). Absent in the payload counts as able to filter.
    time_range_support: bool = True


class ConfigPayload(Payload):
    engines: tuple[ConfigEngine, ...] = Field(default=())

    def enabled(self, categories: str | None) -> tuple[str, ...]:
        selected = set((categories or "general").split(","))
        return tuple(
            e.name
            for e in self.engines
            if e.enabled and not e.disabled and selected.intersection(e.categories)
        )

    def verify_exclusions(self, disabled: tuple[str, ...]) -> None:
        # SearXNG bangs override engines=, and unknown names fall back to its defaults.
        # Even an engine marked disabled is callable. Require its definition to be absent.
        present = sorted(set(disabled).intersection(e.name.lower() for e in self.engines))
        if present:
            raise EngineChoiceMismatch(
                f"SearXNG still lists {', '.join(present)}. Run hearth setup or remove "
                "the engine definitions from your own SearXNG. No search query was sent."
            )


class EngineChoiceMismatch(ValueError):
    """The running server can still route a query to an engine the user turned off."""


def routed_options(query: str, options: SearchOptions, cjk_engines: str) -> SearchOptions:
    # These Unicode blocks cover Han (including extensions), Kana and Hangul.
    cjk = re.search(
        "[\u2e80-\u9fff\uf900-\ufaff\U00020000-\U000323af\uac00-\ud7af\u1100-\u11ff\u3130-\u318f\uff66-\uff9f]",
        query,
    )
    if cjk and cjk_engines and not options.engines:
        return options.model_copy(update={"engines": cjk_engines})
    return options


def _site_host(value: str) -> str:
    """Normalise a host given to `site` or `site:HOST` (strip scheme, path, port, dots)."""
    raw = value.strip().rstrip(",;)")
    if not raw:
        return ""
    if "://" in raw:
        try:
            host = (urlsplit(raw).hostname or "").lower()
        except ValueError:
            return ""
    else:
        host = raw.split("/", 1)[0].split(":", 1)[0].lower()
    host = host.strip(".")
    with suppress(UnicodeError):
        host = host.encode("idna").decode("ascii").lower()
    return host


@dataclass(frozen=True)
class SiteFilter:
    """Host restriction from `options.site` and any inline `site:HOST` in the query."""

    explicit: str | None = None
    inline: tuple[str, ...] = ()

    @property
    def active(self) -> bool:
        return self.explicit is not None or bool(self.inline)

    @property
    def hosts(self) -> tuple[str, ...]:
        leading = (self.explicit,) if self.explicit else ()
        return tuple(dict.fromkeys((*leading, *self.inline)))

    def allows(self, url: str) -> bool:
        if self.explicit and not on_site(url, self.explicit):
            return False
        return not self.inline or any(on_site(url, host) for host in self.inline)


def on_site(url: str, site: str) -> bool:
    """True when `url` is on `site` or a subdomain of it; look-alike hosts return False."""
    try:
        host = (urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return False
    target = _site_host(site)
    if not host or not target:
        return False
    return host == target or host.endswith("." + target)


def site_filter(query: str, site: str | None = None) -> SiteFilter:
    """Extract active host restrictions from `options.site` and inline `site:HOST` operators.

    Quoted literals (`"site:example.com"`), exclusions (`-site:example.com`), and single-label
    tokens without a dot (such as `site:prod` in a log query) are ignored when scanning `query`;
    an explicit `site` option is always honoured.
    """
    explicit = _site_host(site) or None if site else None
    inline: list[str] = []
    for match in _SITE_OP.finditer(_QUOTED.sub(" ", query)):
        host = _site_host(match.group(1))
        if host and "." in host and host not in inline:
            inline.append(host)
    return SiteFilter(explicit=explicit, inline=tuple(inline))


def site_content_words(query: str) -> frozenset[str]:
    """Ignore host operators, numbers, ordinals and short function words.

    Keep words with at least three letters, short uppercase initialisms, and character pairs
    in scripts without spaces. Tokenize slugs and quoted words the same way as ordinary text.
    """
    query = re.sub(
        rf'{_QUOTED.pattern}|(?:^|[\s(])-?site:[^\s"\x27)]+',
        lambda m: m[0] if m[0].startswith('"') else " ",
        query,
        flags=re.I,
    )
    return frozenset(
        fold(word)
        for word in script_words(query, pairs=True)
        if word[0].isalpha()
        and fold(word) not in _SITE_STOP
        and (
            sum(c.isalpha() for c in word) >= 3
            or unspaced(word)
            or (len(word) >= 2 and word.isupper())
        )
    )


def site_word_match(result: SearchResult, terms: frozenset[str]) -> bool:
    parts = urlsplit(result.url)
    host = parts.hostname or ""
    with suppress(UnicodeError):
        host = host.encode("ascii").decode("idna")
    snippet = topic_snippet(result.snippet)
    text = f"{result.title} {snippet} {host} {unquote(parts.path)} {unquote(parts.query)}"
    folded = fold(text)
    # A single Han character in the query can stand within a longer run in the listing.
    return not terms.isdisjoint(script_words(folded, pairs=True)) or any(
        len(t) == 1 and unspaced(t) and t in folded for t in terms
    )


def engine_language(query: str, options: SearchOptions) -> str | None:
    """The `language` SearXNG is asked for: the caller's `lang`, else none for a query
    written in ASCII and every language ("all") for one with other letters.

    Without a language SearXNG applies its `default_lang` (`en` in hearth's settings), and
    its yahoo engine then asks Yahoo for English pages only (`vl=lang_en`). Measured
    2026-11-30: so asked, Yahoo answered questions in Ukrainian, Russian, Greek, Japanese,
    Korean, Arabic, Hebrew, German and Polish with ten unrelated pages each. With "all"
    (`vl=lang_any`) it answered the Korean, Greek, Hebrew and German ones, two Ukrainian,
    the Russian and the Japanese one on topic; one Ukrainian query stayed unrelated
    (search/topic.py handles that). An ASCII query keeps the default, so English searches
    do not change. On 2026-12-01 with the same "all" setting, Yahoo's on-topic counts were
    0/117 Korean results, 0/60 Greek and 0/58 Hebrew. That panel omitted German.
    """
    if options.lang:
        return options.lang
    return None if ascii_words(query) else "all"


def engine_query(query: str, options: SearchOptions) -> str:
    """The query text every engine is sent before any per-engine rewrite."""
    return f"site:{options.site} {query}" if options.site else query


def has_search_syntax(query: str) -> bool:
    return _SYNTAX.search(query) is not None


def plain_words(query: str) -> str:
    """Drop operator keywords (keeping their values), quotes and colons."""
    return " ".join(re.sub('[":]', " ", _OPERATORS.sub("", query)).split())


def engine_queries(query: str, engines: tuple[str, ...]) -> dict[str, str]:
    """The text each engine is asked for: only duckduckgo web loses the search syntax."""
    plain = plain_words(query) if has_search_syntax(query) else query
    return {e: (plain or query) if e == PLAIN_WORDS_ENGINE else query for e in engines}
