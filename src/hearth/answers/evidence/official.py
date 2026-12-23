"""One additional reading when a result identifies the same publisher record exactly."""

import re
from contextvars import ContextVar

from hearth.answers.evidence.query import words
from hearth.engine.adapters.official_urls import target
from hearth.models import SearchOptions, SearchResponse, SearchResult
from hearth.search.parsing import prefer_phrases, site_content_words, site_filter, site_word_match
from hearth.search.result_copies import copy_key, page_key

_FILING = re.compile(
    r"https://www\.sec\.gov(/Archives/edgar/data/(\d{1,10})/(\d{18}))/[\w.-]+\.html?"
)

PRIMARY_MARK = "[Primary source] "


class PrimaryListings:
    """Marks added during one evidence search, inherited by its search tasks."""

    def __init__(self) -> None:
        self._urls: set[str] | None = set()

    def add(self, url: str) -> None:
        if self._urls is not None:
            self._urls.add(url)

    def close(self) -> frozenset[str]:
        urls = frozenset(self._urls or ())
        self._urls = None
        return urls


_PRIMARY_LISTINGS: ContextVar[PrimaryListings | None] = ContextVar("primary_listings", default=None)


def watch_primary_listings() -> PrimaryListings:
    listings = PrimaryListings()
    _PRIMARY_LISTINGS.set(listings)
    return listings


def publisher(host: str) -> str:
    labels = host.split(".")
    suffix = (
        3
        if len(labels) >= 3
        and labels[-2] in {"co", "com", "ac", "gov", "org"}
        and len(labels[-1]) == 2
        else 2
    )
    return ".".join(labels[-suffix:])


# Two letters are too short for a name (AI, TV, US, EU, UK, IT).
_ACRONYM = re.compile(r"\b[A-Z]{3,6}\b")
# Acronyms for things, not bodies: each word is also a site about the thing (etf.com, vpn.com,
# seo.com, api.com), so a question that says ETF does not name etf.com.
_THINGS = frozenset(
    {
        "ETF", "VPN", "SEO", "API", "SQL", "CEO", "FAQ", "PDF", "CSV", "GPU", "CPU", "LLM",
        "SUV", "USA", "RAM", "SSD", "IRA", "HSA", "APR", "APY", "GDP", "CPI", "ATM", "GPS",
        "LED", "USB", "URL", "DNS", "SDK", "REIT", "IPO", "VAT",
    }
)  # fmt: skip


def body_acronyms(question: str) -> frozenset[str]:
    return frozenset(_ACRONYM.findall(question)) - _THINGS


def domain_named(host: str, domain: str, question: str) -> bool:
    return any(
        re.search(rf"(?<![\w.-]){re.escape(name)}(?![\w-]|\.\w)", question, re.I)
        for name in (host, domain)
        # Most questions write out no address, and this is asked of every result.
        if "." in question or "." not in name
    )


# An institution name such as "harbor museum" need not be capitalized in a search.
_INSTITUTIONS = frozenset({"bank", "council", "department", "library", "museum", "university"})


def named_publisher(url: str, question: str, *, acronyms: frozenset[str] | None = None) -> bool:
    host = page_key(url)[0]
    domain = publisher(host)
    if not domain or "." not in domain:
        return False
    if domain_named(host, domain, question):
        return True
    name = re.sub(r"[-_]", "", domain.split(".")[0])
    # A single name can be written in lower case. Joining ordinary topic words
    # (e.g. "breast cancer" in a question naming the USPSTF) does not name their site.
    if len(name) < 4 or name.upper() in _THINGS:
        return False
    if name in words(question).split():
        return True
    if acronyms is None:
        acronyms = body_acronyms(question)
    tokens = re.findall(r"[^\W_]+", question)
    spellings = {name, name.removeprefix("the")}
    for i in range(len(tokens)):
        for j in range(i + 2, min(len(tokens), i + 6) + 1):
            phrase = tokens[i:j]
            if "".join(phrase).casefold() not in spellings:
                continue
            # With a separately named body, capitalization alone can mark the topic:
            # "USPSTF Breast Cancer screening". An explicit domain or site signature
            # can still identify the publisher; a question echo in a headline cannot.
            if phrase[-1].casefold() in _INSTITUTIONS or (
                phrase[0][0].isupper()
                and phrase[-1][0].isupper()
                and not acronyms.difference(phrase)
            ):
                return True
    return False


def _filing_index(response: SearchResponse) -> SearchResult | None:
    # Search for one company can return several companies' filings. A unique issuer
    # page in the list identifies the CIK; otherwise require agreement among filings.
    filings = [(match, r.url) for r in response.results if (match := _FILING.fullmatch(r.url))]
    if not filings:
        return None
    issuers = {
        rec.key
        for r in response.results
        if r.url.startswith(("https://www.sec.gov/", "https://data.sec.gov/"))
        and (rec := target(r.url))
        and rec.kind == "sec"
    } or {match[2].zfill(10) for match, _ in filings}
    if len(issuers) != 1:
        return None
    for m, url in filings:
        if m[2].zfill(10) in issuers:
            if url.endswith(("-index.htm", "-index.html")):
                return None
            acc = m[3][:10] + "-" + m[3][10:12] + "-" + m[3][12:]
            directory = f"https://www.sec.gov/Archives/edgar/data/{m[2]}"
            # EDGAR publishes both a flat index URL and one in the accession directory.
            if any(
                entry.url.removesuffix("l") == f"{directory}/{acc}-index.htm"
                for entry in response.results
            ):
                return None
            return SearchResult(
                title=f"SEC filing index · {acc}", url=f"https://www.sec.gov{m[1]}/{acc}-index.htm"
            )
    return None


def _model_recalls(response: SearchResponse) -> SearchResult | None:
    # The vehicle overview has several tabs. Keep it and add the distinct native
    # recall address only for a single vehicle; evidence coalesces URL fragments.
    vehicles = {
        record
        for r in response.results
        if r.url.startswith(("https://www.nhtsa.gov/vehicle/", "https://nhtsa.gov/vehicle/"))
        and "#" not in r.url
        and (record := target(r.url + "#recalls")) is not None
    }
    if len(vehicles) != 1:
        return None
    vehicle = vehicles.pop()
    return SearchResult(title=f"NHTSA recall campaigns · {vehicle.key}", url=vehicle.endpoint)


def with_primary(
    response: SearchResponse, options: SearchOptions, source: SearchResult, *, slot: int = 0
) -> SearchResponse:
    # The listing's snippet and date move to the record only when it is the record's own page.
    key = copy_key(source.url)
    existing = next((r for r in response.results if copy_key(r.url) == key), None)
    # Keep page reads and engine provenance when the publisher's document was already listed.
    result = source.model_copy(
        update={
            "snippet": source.snippet or (existing.snippet if existing else ""),
            "published": source.published or (existing.published if existing else None),
            "document": existing.document if existing else None,
            "page": existing.page if existing else None,
            "engines": existing.engines if existing else (),
            "engine_ranks": existing.engine_ranks if existing else {},
            "score": existing.score if existing else None,
        }
    )
    if not _matches_scope(response.query, options, result):
        return response
    result = result.model_copy(update={"title": PRIMARY_MARK + result.title})
    others = tuple(r for r in response.results if copy_key(r.url) != key)
    position = min(slot, options.max_results - 1)
    candidates = (*others[:position], result, *others[position:])
    results = prefer_phrases(response.query, candidates)[: options.max_results]
    # The reader receives URLs from the search. Preserve the generated mark without changing
    # the URL, the listing text, or the daemon reply schema.
    if (listings := _PRIMARY_LISTINGS.get()) is not None and result in results:
        listings.add(result.url)
    return response.model_copy(update={"results": results})


def with_companion(
    response: SearchResponse, options: SearchOptions, *, primary: bool = False
) -> SearchResponse:
    if not response.results or options.time_range or options.lang or options.categories:
        return response
    extra = _filing_index(response) or _model_recalls(response)
    if extra is None or not _matches_scope(response.query, options, extra):
        return response
    if any(
        r.url == extra.url or (extra.url.endswith("-index.htm") and r.url == extra.url + "l")
        for r in response.results
    ):
        return response
    if primary:
        return with_primary(response, options, extra, slot=1)
    candidates = (*response.results[:1], extra, *response.results[1:])
    results = prefer_phrases(response.query, candidates)[: options.max_results]
    return response.model_copy(update={"results": results})


def _matches_scope(query: str, options: SearchOptions, result: SearchResult) -> bool:
    site = site_filter(query, options.site)
    if not site.active:
        return True
    terms = site_content_words(query)
    return site.allows(result.url) and (not terms or site_word_match(result, terms))
