"""Read the versioned bioRxiv/medRxiv page and supplement it with its publication record.

The public /pubs endpoint identifies the journal article, but its authors, title and
abstract can describe v1 even when the URL asks for v2. Keep the reading from the page.
"""

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from urllib.parse import urlsplit

from pydantic import BaseModel, ValidationError

from hearth.engine.adapters.common import document
from hearth.engine.adapters.preprint_publication import doi_name
from hearth.engine.direct.client import RawResource
from hearth.engine.document.assemble import from_snapshot, stats
from hearth.engine.html import html_markdown
from hearth.engine.http_first.extract import layout_free_snapshot
from hearth.engine.snapshot.page import Node, PageSnapshot, walk
from hearth.models import Document, ScrapeOptions

log = logging.getLogger(__name__)
_RECORD = re.compile(
    r"/content/(10\.\d{4,9}/(?:\d{4}\.\d{2}\.\d{2}\.)?\d+)(v[1-9]\d*)?(?:\.abstract)?/?"
)


@dataclass(frozen=True, slots=True)
class Record:
    service: str
    doi: str
    version: str

    @property
    def endpoint(self) -> str:
        return f"https://api.biorxiv.org/pubs/{self.service}/{self.doi}"

    @property
    def details(self) -> str:
        return f"https://api.biorxiv.org/details/{self.service}/{self.doi}"


def record(url: str) -> Record | None:
    parts = urlsplit(url)
    host = (parts.hostname or "").removeprefix("www.")
    if host not in {"medrxiv.org", "biorxiv.org"} or parts.query:
        return None
    match = _RECORD.fullmatch(parts.path)
    return Record(host.split(".")[0], match[1], match[2] or "") if match else None


class _Publication(BaseModel):
    preprint_doi: str
    preprint_platform: str
    published_doi: str
    published_journal: str


class _Record(BaseModel):
    collection: tuple[_Publication, ...]


class _Revision(BaseModel):
    doi: str
    server: str
    version: int
    title: str
    authors: str
    date: str
    abstract: str
    published: str | None = None


class _Details(BaseModel):
    collection: tuple[_Revision, ...]


class UnverifiedPage(ValueError):
    """The HTML could not establish the identity and body of the requested revision."""


def _revision_document(
    url: str, item: Record, body: bytes, options: ScrapeOptions, *, has_publication: bool
) -> tuple[Document, str]:
    # /details lists all revisions. Its newest row may be newer than the URL the user read.
    revisions = (
        row
        for row in _Details.model_validate_json(body).collection
        if row.server.casefold() == item.service
        and row.doi.casefold() == item.doi.casefold()
        and row.version > 0
        and (not item.version or f"v{row.version}" == item.version)
    )
    row = max(revisions, key=lambda revision: revision.version, default=None)
    if row is None:
        raise ValueError("The publisher did not return the requested preprint revision")
    text = (
        f"# {row.title}\n\nAuthors: {row.authors}\n\nPosted: {row.date}\n\n## Abstract\n\n"
        f"{html_markdown(row.abstract, url)}\n\n[Publisher's version record]({item.details})"
    )
    if not has_publication and (doi := doi_name(row.published or "")) and doi != item.doi:
        text += f"\n\nPublished DOI: [{doi}](https://doi.org/{doi})"
    return document(url, row.title, text, options), f"v{row.version}"


def _publication(item: Record, body: bytes, options: ScrapeOptions) -> tuple[str, str]:
    try:
        data = _Record.model_validate_json(body)
    except ValidationError:
        log.info("No usable publication record for %s", item.service)
        return "Publication lookup unavailable.", ""
    for row in data.collection:
        doi = doi_name(row.published_doi)
        if (
            row.preprint_doi.casefold() == item.doi.casefold()
            and row.preprint_platform.casefold() == item.service
            and doi
            and doi.casefold() != item.doi.casefold()
            and row.published_journal.strip()
        ):
            link = f"https://doi.org/{doi}"
            label = f"[{doi}]({link})" if options.include_links else doi
            return f"Now published in {' '.join(row.published_journal.split())}. DOI: {label}", link
    return "", ""


def _article(snapshot: PageSnapshot) -> PageSnapshot:
    # The sidebar repeats the paper's title/byline for sharing. Highwire's main column
    # contains the version's byline, tab links, abstract, disclosures and license.
    nodes = tuple(walk(snapshot.root))
    main = next(
        (n for n in nodes if "main-content-wrapper" in n.attrs.get("class", "").split()), None
    )
    if main is None:
        main = next((n for n in nodes if n.tag == "main"), None)
    if main is None or not any(n.tag == "h1" for n in walk(main)):
        raise ValueError("The preprint article was not found")
    head = tuple(n for n in snapshot.root.children if n.tag == "head")
    body = Node("body", rect=main.rect, children=(replace(main, tag="main"),))
    return replace(snapshot, root=replace(snapshot.root, children=(*head, body)))


def _page_document(item: Record, raw: RawResource, options: ScrapeOptions) -> tuple[Document, str]:
    snapshot = layout_free_snapshot(raw)
    # Highwire identifies the version actually served, including on unversioned addresses.
    own = next(
        (
            record(n.attrs.get("content", ""))
            for n in walk(snapshot.root)
            if n.tag == "meta" and n.attrs.get("name") == "citation_public_url"
        ),
        None,
    )
    if (
        not own
        or not own.version
        or own.service != item.service
        or own.doi != item.doi
        or (item.version and own.version != item.version)
    ):
        raise ValueError("The page did not identify the requested preprint version")
    doc = from_snapshot(_article(snapshot), options)
    if not doc.ok:
        raise ValueError("The preprint page was unreadable")
    return doc, own.version


def parse(url: str, resources: Sequence[RawResource], options: ScrapeOptions) -> Document:
    item = record(url)
    assert item is not None
    by_url = {raw.url: raw for raw in resources}
    publication, link = (
        _publication(item, pub.body, options)
        if (pub := by_url.get(item.endpoint))
        else ("Publication lookup unavailable.", "")
    )
    if details := by_url.get(item.details):
        doc, version = _revision_document(
            url, item, details.body, options, has_publication=bool(link)
        )
    else:
        try:
            doc, version = _page_document(item, resources[0], options)
        except ValueError as exc:
            raise UnverifiedPage(str(exc)) from exc
    facts = f"Version: {version}" + (f" · {publication}" if publication else "")
    markdown = facts + "\n\n" + doc.markdown
    links = (
        tuple(dict.fromkeys((*doc.links, link))) if link and options.include_links else doc.links
    )
    return doc.model_copy(
        update={
            "markdown": markdown,
            "links": links,
            "stats": stats(markdown, links),
            "tier": "adapter",
            "content_type": "adapter",
        }
    )
