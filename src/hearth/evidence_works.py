"""Identify copies for evidence counts without treating papers cited by a work as its editions."""

import hashlib
import re
from collections.abc import Mapping
from urllib.parse import unquote, urlsplit

from hearth.engine.adapters.arxiv import paper
from hearth.engine.adapters.rxiv import record
from hearth.engine.recovery.works import identify
from hearth.models import Document

# The /doi/<view>/<DOI> convention also appears on publishers outside the recovery ladder.
_PUBLISHER = re.compile(
    r"/(?:doi/(?:abs/|full/|pdf/|epdf/|epub/|fullhtml/|reader/)?|"
    r"works/(?:doi:|https://doi\.org/)?|article/)?(10\.\d{4,9}/\S+)",
    re.I,
)
_DOI = r"(?:https?://doi\.org/)?(10\.\d{4,9}/[^\s<>\[\]]+)"
_PUBLISHED = re.compile(r"(?:^| · )Published DOI(?: \([^)]+\))?: \[?" + _DOI, re.I | re.M)
_RXIV = re.compile(r"^Version: v\d+ · Now published in [^\n]+?\. DOI: \[?" + _DOI, re.I)
_CATALOG_DOI = re.compile(r"doi:\s*" + _DOI, re.I)
# Some index snippets start with the paper's record identifier. A mention in prose
# (for example, the different paper at S6b [4]) is not the record's identity.
_ARXIV_LISTING = re.compile(r"^(?:Paper · )?arXiv:\s*(\d{4}\.\d{4,5})(?:v\d+)?(?:\s|$)", re.I)


def _address(url: str) -> set[str]:
    try:
        path = urlsplit(url).path
    except ValueError:
        return set()
    if preprint := paper(url):
        return {preprint.doi.casefold()}
    if revision := record(url):
        return {revision.doi.casefold()}
    if work := identify(url):
        return {work.value}
    match = _PUBLISHER.fullmatch(unquote(path).rstrip("/"))
    return {match[1].casefold()} if match else set()


def _record_doi(text: str) -> str:
    paragraphs = text.split("\n\n", 4)
    metadata = paragraphs[1] if len(paragraphs) > 1 else ""
    # Only the record's identifier fields count. References later in an abstract or in
    # the list of citing papers identify other works.
    if metadata.startswith("arXiv:"):
        match = _PUBLISHED.search(metadata)
    elif paragraphs[0].startswith("Version: v"):
        # rxiv's details fallback appends the published DOI as the last paragraph.
        match = _RXIV.match(paragraphs[0]) or _PUBLISHED.match(text.rsplit("\n\n", 1)[-1])
    elif metadata.startswith("PubMed PMID ") and len(paragraphs) > 2:
        fields = iter(paragraphs[2:])
        field = next(fields)
        if re.fullmatch(r"pmc: PMC\d+", field, re.I):
            field = next(fields, "")
        match = _CATALOG_DOI.fullmatch(field.strip())
    else:
        field = metadata if paragraphs[0].startswith("# ") else paragraphs[0]
        match = _CATALOG_DOI.fullmatch(field.strip())
    return match[1].casefold() if match else ""


def work_keys(url: str, doc: Document | None, snippet: str = "") -> frozenset[str]:
    keys = _address(url)
    if doc and doc.ok:
        if doc.final_url != url:
            keys.update(_address(doc.final_url))
        text = doc.markdown
        if doi := _record_doi(text):
            keys.add(doi)
        if text.strip():
            # An engine may give unrelated pages the same boilerplate snippet. Only hash a read.
            plain = " ".join(text.split())
            keys.add("text:" + hashlib.sha256(plain.encode("utf-8", "surrogatepass")).hexdigest())
    elif listing := _ARXIV_LISTING.match(snippet):
        keys.add("10.48550/arxiv." + listing[1])
    return frozenset(keys)


def work_groups(keys: Mapping[int, frozenset[str]]) -> dict[int, int]:
    """Editions form connected groups: a preprint record can link an abstract to a journal DOI."""
    groups: list[tuple[set[str], set[int]]] = []
    for index, identifiers in keys.items():
        aliases, members = set(identifiers), {index}
        separate = []
        for names, indices in groups:
            if aliases.isdisjoint(names):
                separate.append((names, indices))
            else:
                aliases.update(names)
                members.update(indices)
        groups = [*separate, (aliases, members)]
    return {i: min(members) for _, members in groups for i in members}
