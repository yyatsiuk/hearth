"""PubChem record pages read from PUG View, because the site checks every automated browser.

PUG REST turns a compound name into its CID. Only a record's own address is read this way;
search, subpages and addresses with a query stay with the browser.
Sources: https://pubchem.ncbi.nlm.nih.gov/docs/pug-view and .../docs/pug-rest
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import quote, unquote, urlsplit

from hearth.engine.adapters.common import document
from hearth.engine.adapters.json_values import items, mapping, records, text
from hearth.engine.adapters.pubchem_view import section, sources
from hearth.engine.direct.client import RawResource
from hearth.models import Document, ScrapeOptions
from hearth.policy.gate import PolicyGate

if TYPE_CHECKING:
    from hearth.engine.adapters.fetch import FetchContext

_SITE = "https://pubchem.ncbi.nlm.nih.gov"
_REST = f"{_SITE}/rest"
_KEYS = {
    "compound": r"[^/]{1,200}",
    "substance": r"[1-9]\d{0,11}",
    "gene": r"[1-9]\d{0,11}",
    "protein": r"[A-Z][A-Z0-9_]{4,19}(?:\.\d+)?",
    "bioassay": r"[1-9]\d{0,11}",
}
_LABELS = {"CID": "CID", "SID": "SID", "AID": "AID"}
# A whole compound record passes the 5 MB cap for JSON only for the most studied ones.
_MAX_BYTES = 24 * 1024 * 1024
# PubChem allows five requests a second.
_SPACING_S = 0.2


@dataclass(frozen=True, slots=True)
class Target:
    kind: str
    key: str

    @property
    def named(self) -> bool:
        return self.kind == "compound" and not re.fullmatch(r"[1-9]\d{0,11}", self.key)

    @property
    def cids_url(self) -> str:
        return f"{_REST}/pug/compound/name/{quote(self.key, safe='')}/cids/JSON"

    def view_url(self, key: str) -> str:
        return f"{_REST}/pug_view/data/{self.kind}/{quote(key, safe='')}/JSON"


def target(url: str) -> Target | None:
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme != "https" or parts.netloc.lower() != urlsplit(_SITE).netloc or parts.query:
        return None
    found = re.fullmatch(r"/(compound|substance|gene|protein|bioassay)/([^/]+)/?", parts.path)
    if found is None:
        return None
    key = unquote(found[2]).strip()
    if not key or not re.fullmatch(_KEYS[found[1]], key):
        return None
    return Target(found[1], key)


def _cids(body: bytes) -> list[str]:
    listed = mapping(mapping(json.loads(body)).get("IdentifierList")).get("CID")
    found = [value for value in map(text, items(listed)) if value.isdecimal() and value != "0"]
    if not found:
        raise ValueError("PubChem named no compound for this name")
    return found


async def read(ctx: FetchContext, record: Target) -> str:
    if isinstance(ctx.gate, PolicyGate):
        ctx.gate.set_service_floor(_REST, _SPACING_S)
    key = record.key
    if record.named:
        key = _cids((await ctx.fetch(record.cids_url)).body)[0]
    await ctx.fetch(record.view_url(key), max_bytes=_MAX_BYTES)
    return "pubchem"


def parse(url: str, resources: Sequence[RawResource], options: ScrapeOptions) -> Document:
    record = target(url)
    if record is None or len(resources) != 1 + record.named:
        raise ValueError("Not a PubChem record reading")
    view = mapping(mapping(json.loads(resources[-1].body)).get("Record"))
    title, kind = text(view.get("RecordTitle")), text(view.get("RecordType"))
    number = text(view.get("RecordNumber")) or text(view.get("RecordAccession"))
    names = sources(view.get("Reference"))
    body = [s for entry in records(view.get("Section")) if (s := section(entry, names))]
    if not title or not number or not body:
        raise ValueError("PubChem returned no readable record")
    head = [f"# {title}", f"PubChem {_LABELS.get(kind, kind)} {number} · from PubChem's PUG View"]
    if record.named:
        first, *others = _cids(resources[0].body)
        more = f" (also {', '.join(others[:10])})" if others else ""
        head.append(f'Name "{record.key}" resolved to CID {first}{more}.')
    return document(url, title, "\n\n".join([*head, *body]), options)
