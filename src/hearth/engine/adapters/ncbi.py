"""NCBI record pages read from E-utilities, because the site checks every automated browser.

Gene, ClinVar and SNP come from the document summary; a nucleotide or protein record is the
GenBank or GenPept flat file the page itself shows. Only a record's own address is read this
way: searches, other views (any query) and other databases stay with the browser.
Source: https://www.ncbi.nlm.nih.gov/books/NBK25499/
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import unquote_plus, urlencode, urlsplit

from hearth.engine.adapters.common import document
from hearth.engine.adapters.errors import AdapterEndpointError
from hearth.engine.adapters.json_values import mapping, text
from hearth.engine.adapters.ncbi_summaries import RENDERERS
from hearth.engine.direct.client import RawResource
from hearth.engine.direct.resources import decode_text
from hearth.models import Document, ScrapeOptions
from hearth.policy.gate import PolicyGate

if TYPE_CHECKING:
    from hearth.engine.adapters.fetch import FetchContext

_EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
_HOSTS = frozenset({"www.ncbi.nlm.nih.gov", "ncbi.nlm.nih.gov"})
# E-utilities allows three requests a second without a key.
_SPACING_S = 1 / 3
_NUMBER = r"([1-9]\d{0,11})"
# RefSeq (NM_000546), GenBank (U49845, AAB59451) and UniProt (P04637) accessions.
_ACCESSION = r"((?:[A-Z]{2}_\d{6,}|[A-Z]{1,6}\d{5,}|[OPQ]\d[A-Z0-9]{3}\d)(?:\.\d+)?)"
_PATHS = {
    "gene": rf"/gene/{_NUMBER}/?",
    "clinvar": rf"/clinvar/variation/{_NUMBER}/?",
    "snp": rf"/snp/rs{_NUMBER}/?",
    "nuccore": rf"/nuccore/{_ACCESSION}/?",
    "protein": rf"/protein/{_ACCESSION}/?",
}
_FLAT = {"nuccore": "gb", "protein": "gp"}
# Flat-file keywords that open a part worth its own heading.
_PARTS = {"REFERENCE": "References", "COMMENT": "Comment", "FEATURES": "Features",
          "ORIGIN": "Sequence", "CONTIG": "Sequence"}  # fmt: skip


@dataclass(frozen=True, slots=True)
class Record:
    kind: str
    key: str

    @property
    def endpoint(self) -> str:
        if form := _FLAT.get(self.kind):
            query = {"db": self.kind, "id": self.key, "rettype": form, "retmode": "text"}
            return f"{_EUTILS}/efetch.fcgi?{urlencode({**query, 'tool': 'hearth'})}"
        query = {"db": self.kind, "id": self.key, "retmode": "json", "tool": "hearth"}
        return f"{_EUTILS}/esummary.fcgi?{urlencode(query)}"


def target(url: str) -> Record | None:
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme != "https" or parts.netloc.lower() not in _HOSTS or parts.query:
        return None
    for kind, pattern in _PATHS.items():
        if found := re.fullmatch(pattern, parts.path):
            return Record(kind, found[1])
    return None


def _no_sequence(raw: RawResource) -> bool:
    """efetch answers an unknown accession with HTTP 400 and this sentence, letters spaced."""
    said = unquote_plus(raw.body.decode("utf-8", "replace")).replace(" ", "")
    return raw.status == 400 and "Failedtoretrievesequence" in said


async def read(ctx: FetchContext, record: Record) -> str:
    if isinstance(ctx.gate, PolicyGate):
        ctx.gate.set_service_floor(record.endpoint, _SPACING_S)
    try:
        await ctx.fetch(record.endpoint)
    except AdapterEndpointError as exc:
        if record.kind not in _FLAT or not _no_sequence(exc.resource):
            raise
        ctx.resources.append(exc.resource)
    return "ncbi"


def _not_found(url: str, raw: RawResource) -> Document:
    return Document(
        url=url,
        final_url=url,
        tier="adapter",
        status="not_found",
        error="NCBI has no record with this identifier.",
        fetched_at=raw.fetched_at,
    )


def _flat_file(record: Record, flat: str) -> tuple[str, str]:
    lines = flat.strip().removesuffix("//").rstrip().splitlines()
    fields = {word: rest.strip() for word, _, rest in (line.partition(" ") for line in lines)}
    wanted = "VERSION" if "." in record.key else "ACCESSION"
    named = fields.get(wanted, "").split()
    if not lines or not lines[0].startswith("LOCUS") or named[:1] != [record.key]:
        raise ValueError("E-utilities did not return this sequence record")
    parts: list[tuple[str, list[str]]] = [("Record", [])]
    for line in lines:
        heading = _PARTS.get(line.partition(" ")[0])
        if heading and heading != parts[-1][0]:
            parts.append((heading, []))
        parts[-1][1].append(line)
    definition = re.search(r"^DEFINITION +(.*(?:\n {12}.*)*)", flat, re.M)
    title = " ".join(definition[1].split()) if definition else record.key
    blocks = [f"## {name}\n\n```\n" + "\n".join(body) + "\n```" for name, body in parts]
    return title, "\n\n".join(blocks)


def _summary(record: Record, body: bytes) -> tuple[str, str] | None:
    """Title and body; None when the service says it has no such record."""
    entry = mapping(mapping(mapping(json.loads(body)).get("result")).get(record.key))
    if failure := text(entry.get("error")):
        if failure == "cannot get document summary":
            return None
        raise ValueError("E-utilities could not supply this summary")
    return RENDERERS[record.kind](entry, record.key)


def parse(url: str, resources: Sequence[RawResource], options: ScrapeOptions) -> Document:
    record = target(url)
    if record is None or len(resources) != 1:
        raise ValueError("Not an NCBI record reading")
    raw = resources[0]
    if _no_sequence(raw):
        return _not_found(url, raw)
    if record.kind in _FLAT:
        read_as = _flat_file(record, decode_text(raw))
    elif (found := _summary(record, raw.body)) is None:
        return _not_found(url, raw)
    else:
        read_as = found
    title, body = read_as
    origin = f"NCBI {record.kind} record {record.key} · from NCBI's E-utilities"
    return document(url, title, f"# {title}\n\n{origin}\n\n{body}", options)
