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

from hearth.engine.adapters.preprint_publication import doi_name
from hearth.engine.direct import RawResource
from hearth.engine.documents import from_snapshot, stats
from hearth.engine.http_first.extract import layout_free_snapshot
from hearth.engine.snapshot import Node, PageSnapshot, walk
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


def _publication(item: Record, body: bytes, options: ScrapeOptions) -> tuple[str, str]:
    try:
        data = _Record.model_validate_json(body)
    except ValidationError:
        log.info("No usable publication record for %s", item.doi)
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


def parse(url: str, resources: Sequence[RawResource], options: ScrapeOptions) -> Document:
    item = record(url)
    assert item is not None
    snapshot = layout_free_snapshot(resources[0])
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
    publication, link = (
        _publication(item, resources[1].body, options)
        if len(resources) > 1
        else ("Publication lookup unavailable.", "")
    )
    facts = f"Version: {own.version}" + (f" · {publication}" if publication else "")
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
