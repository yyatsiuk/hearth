"""A reading and the artifacts that produced it."""

from __future__ import annotations

from dataclasses import dataclass

from hearth.engine.adapters.capture import AdapterCapture
from hearth.engine.ladder.signed_in import SignedIn
from hearth.engine.snapshot.page import PageSnapshot
from hearth.models import Document
from hearth.raw_resource import RawResource


@dataclass(frozen=True, slots=True)
class ScrapeResult:
    document: Document
    snapshot: PageSnapshot | None = None
    raw: RawResource | None = None
    adapter: AdapterCapture | None = None
    # The connected browser's note on a public result that stands (engine/ladder/signed_in.py).
    note: SignedIn | None = None
    # The public result a connected reading answered in place of; cached as on main.
    replaced: Document | None = None
    # An exceptional failure in the optional retry must leave the original verdict in place.
    stop_recovery: bool = False
    # Source for a row query or save from the cached workbook preview.
    workbook: bytes | None = None
    # The recovery advice is transient. Never store it as a new failure at this address.
    remembered_recovery: bool = False
