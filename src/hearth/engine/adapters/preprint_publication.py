"""Identify the journal edition of a preprint without mistaking a repository DOI for it."""

import logging
import re

from pydantic import BaseModel, ValidationError

log = logging.getLogger(__name__)


def doi_name(value: str) -> str:
    value = value.removeprefix("https://doi.org/").strip()
    return value if re.fullmatch(r"10\.\d{4,9}/[^\s<>\[\]]+", value, re.I) else ""


class _Source(BaseModel):
    type: str | None = None
    display_name: str | None = None


class _Location(BaseModel):
    doi: str | None = None
    source: _Source | None = None
    version: str | None = None
    is_published: bool = False


class _Biblio(BaseModel):
    volume: str | None = None
    issue: str | None = None
    first_page: str | None = None
    last_page: str | None = None

    def reference(self, journal: str) -> str:
        volume = (self.volume or "") + (f"({self.issue})" if self.issue else "")
        pages = self.first_page or ""
        if pages and self.last_page and self.last_page != pages:
            pages += "-" + self.last_page
        return ", ".join(filter(None, (" ".join(filter(None, (journal, volume))), pages)))


class _Work(BaseModel):
    doi: str | None = None
    locations: tuple[_Location, ...] = ()
    biblio: _Biblio = _Biblio()


def indexed_publication(data: object, preprint_doi: str) -> tuple[str, str]:
    """A location for this exact preprint and a journal's published location on the same work."""
    try:
        work = _Work.model_validate(data)
    except ValidationError:
        log.info("OpenAlex publication locations unavailable")
        return "", ""
    preprint = preprint_doi.casefold()
    doi = doi_name(work.doi or "")
    if (
        not doi
        or doi.casefold() == preprint
        or not any(doi_name(loc.doi or "").casefold() == preprint for loc in work.locations)
    ):
        return "", ""
    for loc in work.locations:
        if (
            loc.is_published
            and loc.version == "publishedVersion"
            and loc.source
            and loc.source.type == "journal"
            and loc.source.display_name
            and doi_name(loc.doi or "").casefold() == doi.casefold()
        ):
            return work.biblio.reference(loc.source.display_name), doi
    return "", ""
