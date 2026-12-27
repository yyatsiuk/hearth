"""Validated SearXNG payloads and pure query routing and rewriting."""

import logging
import re
import unicodedata
from collections.abc import Callable, Iterator, Sequence
from contextlib import suppress
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from hearth.models import SearchOptions, SearchResult
from hearth.reply_memo import per_reply
from hearth.search.snippet_parts import topic_snippet
from hearth.text.words import STOP, WORD_OR_MARK, ascii_words, fold, script_words, unspaced

logger = logging.getLogger(__name__)
# SearXNG's duckduckgo web fails on quotes and word: forms (2026-11-17: 0 of 75 answered).
PLAIN_WORDS_ENGINE = "duckduckgo web"
# Shown on that engine's health line when it answered a rewritten query.
PLAIN_WORDS_NOTE = "asked for the plain words"
_SYNTAX = re.compile(r'"|\w:')
_OPERATORS = re.compile(r"\b(?:site|inurl|intitle|filetype|ext):", re.IGNORECASE)
# Standalone `site:HOST` outside quotes; rejects `-site:` exclusions and `website:`. A quoted span
# is blanked out with NUL before these patterns read the query, and no host contains one.
_BLANK = "\x00"
_SITE_OP = re.compile(r"(?:^|[\s(])site:([^\s\"')\x00]+)", re.IGNORECASE)
_SITE_TOKEN = re.compile(r"(?:^|[\s(])-?site:[^\s\"')\x00]+", re.IGNORECASE)
_HOST_OPERATOR = re.compile(r"(?<![^\s(])site:([^\s\"')\x00]+)\s*", re.IGNORECASE)
# Short grammatical words left after the length cutoff (English and the measured queries).
_SITE_STOP = STOP | {
    "aux", "but", "can", "das", "den", "der", "des", "die", "did", "ein", "est", "has",
    "its", "les", "par", "pas", "per", "que", "qui", "une", "und", "was", "wer", "who", "wie",
}  # fmt: skip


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


_EXCLUDED_SITE = re.compile(r"(?<![^\s(])-site:([^\s\"')\x00]+)\s*", re.IGNORECASE)


def field_filters(query: str, site: str | None = None) -> tuple[str, str | None, tuple[str, ...]]:
    """For a service with filter fields: the words, one site to keep and the hosts to leave out.

    Several sites stay in the words as `site:` operators, and so does a filter with a path.
    """
    excluded: list[str] = []

    def take(match: re.Match[str]) -> str:
        host = _site_host(match[1])
        if "." not in host or "/" in match[1]:
            return match[0]
        excluded.append(host)
        return ""

    words = _edit_unquoted(query, _EXCLUDED_SITE, take).strip()
    hosts = site_filter(words, site).hosts
    only = hosts[0] if len(hosts) == 1 else None
    if only:
        words = _edit_unquoted(
            words, _HOST_OPERATOR, lambda m: "" if _site_host(m[1]) == only else m[0]
        ).strip()
    elif site:
        words = f"site:{site} {words}"
    # The service refuses a query of operators alone.
    return (words, only, tuple(excluded)) if words else (query, None, ())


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

    Quoted literals (`"site:example.com"`, in any quotes that phrase matching reads),
    exclusions (`-site:example.com`), and single-label tokens without a dot (such as `site:prod`
    in a log query) are ignored when scanning `query`; an explicit `site` option is always
    honoured.
    """
    explicit = _site_host(site) or None if site else None
    inline: list[str] = []
    for match in _SITE_OP.finditer(_unquoted(query)):
        host = _site_host(match.group(1))
        if host and "." in host and host not in inline:
            inline.append(host)
    return SiteFilter(explicit=explicit, inline=tuple(inline))


def site_content_words(query: str) -> frozenset[str]:
    """Ignore host operators, numbers, ordinals and short function words.

    Keep words with at least three letters, short uppercase initialisms, and character pairs
    in scripts without spaces. Tokenize slugs and quoted words the same way as ordinary text.
    """
    query = _edit_unquoted(query, _SITE_TOKEN, lambda _: " ")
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


_CYRILLIC = frozenset("абвгґдеєёжзиіїйклмнопрстуфхцчшщъыьэюя")
# Urdu and Persian add letters outside this alphabet.
_ARABIC = frozenset("ءآأؤإئابتثجحخدذرزسشصضطظعغفقكلمنهوىيّةٱ")


def letter_language(query: str) -> str | None:
    letters = {c for c in unicodedata.normalize("NFKC", query).lower() if c.isalpha()}
    by_script: dict[str, set[str]] = {}
    for c in letters:
        script = unicodedata.name(c, "").partition(" ")[0]
        if script != "LATIN":  # A product name such as Instagram can accompany any script.
            by_script.setdefault(script, set()).add(c)

    scripts = set(by_script)
    if scripts == {"CYRILLIC"} and by_script["CYRILLIC"] <= _CYRILLIC:
        # Kazakh with і and и but no other identifying letter can select Ukrainian.  # noqa: RUF003
        uk = not letters.isdisjoint("їєґ") or set("іи") <= letters
        ru = len(letters.intersection("ыэёъ")) >= 2
        if uk and letters.isdisjoint("ыэъё"):
            return "uk"
        if ru and letters.isdisjoint("іїєґ"):
            return "ru"
    # Require the Arabic feminine ending ة because Persian and Urdu also use hamza spellings.
    if scripts == {"ARABIC"} and "ة" in letters and by_script["ARABIC"] <= _ARABIC:
        return "ar"
    # Han alone is shared. Kana or Hangul identifies the accompanying script.
    if scripts - {"CJK", "IDEOGRAPHIC"} == {"HANGUL"}:
        return "ko"
    kana = {"HIRAGANA", "KATAKANA"}
    if scripts & kana and scripts <= kana | {"CJK", "IDEOGRAPHIC", "KATAKANA-HIRAGANA"}:
        return "ja"
    return {"GREEK": "el", "HEBREW": "he"}.get(next(iter(scripts))) if len(scripts) == 1 else None


def engine_language(query: str, options: SearchOptions, engine: str = "") -> str | None:
    """Use the caller's locale, keeping the English default on ASCII and Yahoo unfiltered.

    The adapter sends English headers for "all". Its HTTP 202 replies can leave it
    without a listings link; the server does not identify the reason for the 202.
    """
    if options.lang:
        return options.lang
    if ascii_words(query):
        return None
    if engine == PLAIN_WORDS_ENGINE:
        return letter_language(query) or "all"
    return "all"


def engine_query(query: str, options: SearchOptions) -> str:
    """The query text every engine is sent before any per-engine rewrite."""
    return f"site:{options.site} {query}" if options.site else query


def host_form(query: str, site: str | None = None) -> str:
    """The query with each site restriction named as an ordinary word instead of `site:`.

    Engines differ in what they do with `site:`: Yahoo ignores it, Yandex can answer nothing,
    Naver can list one page that shares no query word. Every engine reads a host written as a
    word. Quoted phrases, exclusions (`-site:`) and tokens that are not hosts stay as they are.
    """
    hosts = site_filter(query, site).hosts
    kept = _edit_unquoted(
        query, _HOST_OPERATOR, lambda m: m[0] if "." not in _site_host(m[1]) else ""
    )
    return " ".join(part for part in (kept.strip(), *hosts) if part)


def has_search_syntax(query: str) -> bool:
    return _SYNTAX.search(query) is not None


def plain_words(query: str) -> str:
    """Drop operator keywords (keeping their values), quotes and colons."""
    return " ".join(re.sub('[":]', " ", _OPERATORS.sub("", query)).split())


def engine_queries(query: str, engines: tuple[str, ...]) -> dict[str, str]:
    """The text each engine is asked for: only duckduckgo web loses the search syntax."""
    plain = plain_words(query) if has_search_syntax(query) else query
    return {e: (plain or query) if e == PLAIN_WORDS_ENGINE else query for e in engines}


# Pair the delimiters so a dangling or empty quote cannot consume the next phrase.
_PAIRS = ('""', "«»", "„“", "“”", "「」", "『』")
# An apostrophe inside a word belongs to that word, including inside a quoted phrase.
_SINGLE_QUOTE = (
    rf"(?<!{WORD_OR_MARK})‘(?=\w)"  # noqa: RUF001
    rf"(?P<single>(?:[^‘’]|(?<={WORD_OR_MARK})’(?=\w))+)"  # noqa: RUF001
    rf"(?<={WORD_OR_MARK})’(?!{WORD_OR_MARK})"  # noqa: RUF001
)
_PHRASE_QUOTES = re.compile(
    "|".join(f"{p[0]}([^{p[1]}]*){p[1]}" for p in _PAIRS) + "|" + _SINGLE_QUOTE
)


def _quoted_pairs(text: str) -> Iterator[re.Match[str]]:
    for match in _PHRASE_QUOTES.finditer(text):
        single = match["single"]
        if single is None or len(script_words(single.replace("’", "").replace("'", ""))) >= 2:  # noqa: RUF001
            yield match


def has_quoted_pair(text: str) -> bool:
    return next(_quoted_pairs(text), None) is not None


def _unquoted(text: str) -> str:
    """The text with each quoted span, in any quotes phrase matching reads, blanked out."""
    chars = list(text)
    for match in _quoted_pairs(text):
        chars[match.start() : match.end()] = _BLANK * (match.end() - match.start())
    return "".join(chars)


def _edit_unquoted(
    text: str, pattern: re.Pattern[str], edit: Callable[[re.Match[str]], str]
) -> str:
    """`pattern` matched outside the quoted spans; each match is replaced in the text as written."""
    parts: list[str] = []
    end = 0
    for match in pattern.finditer(_unquoted(text)):
        parts += [text[end : match.start()], edit(match)]
        end = match.end()
    return "".join((*parts, text[end:]))


def _separator(char: str) -> bool:
    return char.isspace() or unicodedata.category(char).startswith("P")


def _fold_phrase(text: str) -> str:
    text = fold(text)
    separators = "".join(filter(_separator, set(text)))
    # Punctuation between quoted words folds to a space, so "new york" matches "New. York".
    # What the text begins and ends with stays.
    core = text.strip(separators)
    if not core:
        return " ".join(text.split())
    before, _, after = text.partition(core)
    inner = core.translate(dict.fromkeys(map(ord, separators), " "))
    return " ".join(f"{before}{inner}{after}".split())


def _phrases(query: str) -> Iterator[tuple[str, re.Pattern[str]]]:
    for match in _quoted_pairs(query):
        if match.start() and query[match.start() - 1] == "-":
            continue
        text = "".join(match.groups(default=""))
        phrase = _fold_phrase(text)
        if not phrase:
            continue
        # A continuous Japanese title can contain the exact phrase inside a longer run.
        left = r"(?<!\w)" if phrase[0].isalnum() and not unspaced(phrase[0]) else ""
        right = r"(?!\w)" if phrase[-1].isalnum() and not unspaced(phrase[-1]) else ""
        yield text, re.compile(left + re.escape(phrase) + right)


@per_reply
def phrase_patterns(query: str) -> tuple[re.Pattern[str], ...]:
    return tuple(pattern for _, pattern in _phrases(query))


@per_reply
def _phrase_fields(title: str, snippet: str, url: str) -> tuple[str, ...]:
    fields = (title, snippet, unquote(url))
    # Keep literal field matches too, e.g. a query ending in "#" inside a longer title.
    return tuple(_fold_phrase(field) for field in fields) + tuple(fold(field) for field in fields)


def missing_phrase(phrases: Sequence[re.Pattern[str]], title: str, snippet: str, url: str) -> bool:
    if not phrases:
        return False
    folded = _phrase_fields(title, snippet, url)
    return any(not any(p.search(field) for field in folded) for p in phrases)


def prefer_phrases(query: str, rows: tuple[SearchResult, ...]) -> tuple[SearchResult, ...]:
    phrases = phrase_patterns(query)
    if not phrases:
        return rows
    return tuple(sorted(rows, key=lambda r: missing_phrase(phrases, r.title, r.snippet, r.url)))


def phrase_names(query: str) -> tuple[str, ...]:
    """The quoted phrases as a reply names them."""
    return tuple("«" + " ".join(text.split()) + "»" for text, _ in _phrases(query))


def phrase_warning(query: str, rows: Sequence[SearchResult]) -> str:
    phrases = tuple(_phrases(query))
    if not phrases:
        return ""
    patterns = tuple(pattern for _, pattern in phrases)
    if any(not missing_phrase(patterns, r.title, r.snippet, r.url) for r in rows):
        return ""
    names = ", ".join(phrase_names(query))
    if len(phrases) == 1:
        return f"No result contains the quoted phrase {names}."
    return f"No result contains all quoted phrases ({names})."
