"""Route 1: name the work a publisher page shows by an identifier in its URL, and find
open copies of that same work in OpenAlex.

Identity rests on the DOI, never on text: on 2026-11-17 a first try that accepted any page
containing the walled page's quoted text was wrong 4 times out of 5 (a conference digest,
a proceedings index, the paper a commentary was about). OpenAlex is the successor to
Unpaywall (same team and data; Unpaywall's own API wants an e-mail address on every call),
and a single-work lookup by DOI is free and needs no key (help.openalex.org, checked
2026-11-17). Title search is not used: it spends the keyless budget ($0.10 a day shared by
everyone behind one address) and anonymous search answered 429 while this was built.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal
from urllib.parse import unquote, urlsplit

from pydantic import BaseModel, ConfigDict, ValidationError

_OPENALEX = "https://api.openalex.org/works"
_SELECT = "id,doi,title,type,locations"
_DOI = re.compile(r"^(10\.\d{4,9}/\S+)$")
# Publisher paths that hold a DOI: an optional view segment, then the DOI itself.
_DOI_PATH = re.compile(r"^/doi/(?:(?:abs|full|pdf|epdf|epub|fullHtml|reader)/)?(10\..+)$")
_SPRINGER_PATH = re.compile(r"^/(?:article|chapter|content/pdf)/(10\..+?)(?:\.pdf)?$")
_RESOLVERS = frozenset({"doi.org", "dx.doi.org", "oadoi.org"})
_DOI_HOSTS = frozenset(
    {
        "dl.acm.org",
        "journals.sagepub.com",
        "onlinelibrary.wiley.com",
        "www.tandfonline.com",
        "pubs.acs.org",
    }
)
# Copies on these hosts are no copies: they are the walled publishers themselves (measured
# 2026-11-17: OpenAlex's only open location for Spanner was the ACM PDF that is blocked).
WALLED = frozenset(
    {
        *_RESOLVERS,
        *_DOI_HOSTS,
        "link.springer.com",
        "www.sciencedirect.com",
        "www.researchgate.net",
        "ieeexplore.ieee.org",
        "www.semanticscholar.org",
        "openreview.net",
    }
)
# OpenAlex types that are not a paper: a proceedings volume is an index of papers.
_NOT_A_PAPER = frozenset({"paratext", "erratum", "retraction"})
MAX_COPIES = 2


@dataclass(frozen=True, slots=True)
class Work:
    scheme: Literal["doi"]
    value: str

    @property
    def label(self) -> str:
        return f"{self.scheme}:{self.value}"

    @property
    def openalex_url(self) -> str:
        return f"{_OPENALEX}/doi:{self.value}?select={_SELECT}"


@dataclass(frozen=True, slots=True)
class Location:
    url: str
    version: str


class _Source(BaseModel):
    model_config = ConfigDict(extra="ignore")
    display_name: str | None = None
    type: str | None = None


class _Location(BaseModel):
    model_config = ConfigDict(extra="ignore")
    is_oa: bool = False
    landing_page_url: str | None = None
    pdf_url: str | None = None
    version: str | None = None
    source: _Source | None = None


class _Work(BaseModel):
    model_config = ConfigDict(extra="ignore")
    doi: str | None = None
    type: str | None = None
    locations: tuple[_Location, ...] = ()


def _doi(candidate: str) -> Work | None:
    value = unquote(candidate).strip().rstrip("/").lower()
    return Work("doi", value) if _DOI.match(value) else None


def identify(url: str) -> Work | None:
    """The work a publisher URL names, from a DOI in its path; None without one."""
    parts = urlsplit(url)
    host, path = (parts.hostname or "").lower(), parts.path
    if host in _RESOLVERS:
        return _doi(path.lstrip("/"))
    if host in _DOI_HOSTS and (match := _DOI_PATH.match(path)):
        return _doi(match[1])
    if host == "link.springer.com" and (match := _SPRINGER_PATH.match(path)):
        return _doi(match[1])
    return None


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def _copy_url(location: _Location) -> str | None:
    landing, pdf = location.landing_page_url or "", location.pdf_url or ""
    for url in (landing, pdf):
        if _host(url) in {"arxiv.org", "www.arxiv.org"}:
            # The abstract page reads arXiv's HTML edition, which keeps math and sections.
            identifier = re.sub(r"\.pdf$", "", urlsplit(url).path.split("/", 2)[-1])
            return f"https://arxiv.org/abs/{identifier}"
    return pdf or landing or None


def _rank(location: _Location, url: str) -> int:
    if _host(url) == "arxiv.org":
        return 0
    if location.source is not None and location.source.type == "repository":
        return 1
    return 2


def open_locations(body: bytes, work: Work, *, blocked_host: str) -> tuple[Location, ...]:
    """Open copies of `work` in an OpenAlex answer, best first, never on a walled host.

    Raises ValueError for a payload that is not an OpenAlex work.
    """
    try:
        record = _Work.model_validate_json(body)
    except ValidationError as exc:
        raise ValueError("OpenAlex answer is not a work") from exc
    # The answer must be about the DOI asked for; anything else is not this work.
    if record.doi is None or _doi(record.doi.removeprefix("https://doi.org/")) != work:
        return ()
    if record.type in _NOT_A_PAPER:
        return ()
    found: list[tuple[int, Location]] = []
    for location in record.locations:
        url = _copy_url(location) if location.is_oa else None
        if url is None or not url.startswith(("https://", "http://")):
            continue
        host = _host(url)
        if host == blocked_host or host in WALLED:
            continue
        if url not in {seen.url for _, seen in found}:
            found.append((_rank(location, url), Location(url, location.version or "")))
    found.sort(key=lambda pair: pair[0])
    return tuple(location for _, location in found[:MAX_COPIES])
