"""Shared admission and coverage rules for the two auction families."""

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit

from hearth.models import Document
from hearth.offers.cars.contracts import Batch, CarQuery, Coverage, ReadTarget, Row
from hearth.offers.cars.privacy import contact_path
from hearth.offers.cars.read_limits import limit_note

Role = Literal["inventory", "record", "detail"]
Status = Literal[
    "ok", "partial", "empty", "refused", "paywall", "not_found", "error", "unsupported", "skipped"
]
Extractor = Callable[["AuctionSource", CarQuery, ReadTarget, Document], tuple[Row, ...]]
AutoRoute = Callable[[CarQuery], str | None]
PageNotes = Callable[[CarQuery, Document], tuple[str, int | None]]

_REFUSAL = re.compile(
    r"^(?:verification (?:failed|required)|(?:human|security) verification|access denied|"
    r"just a moment\.{0,3}|(?:please )?(?:verify|confirm) (?:that )?you are (?:a )?human|"
    r"too many requests|request blocked|attention required!?|sign in to (?:continue|view this lot))"
    r"(?:[.!…]|\s*[:—-].*)?$",
    re.I,
)
_PAYWALL = re.compile(
    r"^(?:subscribe|upgrade|become an insider) to "
    r"(?:continue|view (?:this|the) (?:page|lot|auction))[.!]?$",
    re.I,
)
_MANUAL = "Open this public page in your browser."
_SLUG = r"[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)*"
_CAB_MODEL_SEARCH = rf"/search/({_SLUG})/({_SLUG})/?"


def _markers(doc: Document) -> tuple[str, ...]:
    return tuple(
        line.strip(" #*\t")
        for line in (doc.title or "", *doc.markdown.splitlines()[:35])
        if line.strip()
    )


def _page_failure(  # noqa: PLR0911 - one per outcome
    doc: Document,
) -> tuple[Status, str, str | None] | None:
    """The status, the reason and what a person can do about it (None when nothing)."""
    if note := limit_note(doc):
        return note.status, note.reason, note.action
    markers = _markers(doc)
    if (
        doc.status in {"blocked", "login_wall", "consent_wall"}
        or doc.http_status in {401, 403, 405}
        or any(_REFUSAL.fullmatch(line) for line in markers)
    ):
        return "refused", "Publisher refused this public read.", _MANUAL
    if doc.http_status == 402 or any(_PAYWALL.fullmatch(line) for line in markers):
        return "paywall", "Publisher requires paid access.", _MANUAL
    if doc.status == "not_found" or doc.http_status in {404, 410}:
        return "not_found", "Publisher could not find this public page.", None
    if doc.status == "unsupported":
        return "unsupported", "The read did not supply usable public text.", None
    if not doc.ok or (doc.http_status is not None and doc.http_status >= 400):
        return "error", "Auction page read failed.", None
    return None


@dataclass(frozen=True)
class AuctionSource:
    key: str
    host: str
    # The pattern is matched against the entire path and query, never against a URL prefix.
    routes: tuple[tuple[str, Role], ...]
    extract: Extractor | None = None
    automatic: AutoRoute | None = None
    page_notes: PageNotes | None = None

    def role(self, url: str) -> Role | None:
        if not url.startswith(f"https://{self.host}/") or len(url) > 450:
            return None
        if "#" in url or any(not char.isprintable() or char.isspace() for char in url):
            return None
        parts = urlsplit(url)
        if parts.netloc != self.host or contact_path(parts.path):
            return None
        path = parts.path + (f"?{parts.query}" if "?" in url else "")
        return next((role for regex, role in self.routes if re.fullmatch(regex, path)), None)

    def matches(self, url: str) -> bool:
        return self.role(url) is not None

    def targets(self, q: CarQuery) -> tuple[ReadTarget, ...]:
        if q.urls:
            return tuple(
                ReadTarget(source=self.key, url=url, role=role)
                for url in q.urls
                if (role := self.role(url)) is not None
            )
        url = self.automatic(q) if self.automatic else None
        if url and (role := self.role(url)):
            return (ReadTarget(source=self.key, url=url, role=role),)
        return ()

    def parse(self, q: CarQuery, target: ReadTarget, doc: Document) -> Batch:
        if target.source != self.key or not self.matches(target.url):
            return self.batch(target, doc, "unsupported", "URL outside the public auction routes.")
        if result := self.failure(target, doc):
            return result
        if self.extract is None:
            return self.batch(
                target, doc, "unsupported", "No verified public lot parser for this route."
            )
        observations = self.extract(self, q, target, doc)
        rows = tuple(row for row in observations if _eligible(q, row))
        note, total = self.page_notes(q, doc) if self.page_notes else ("", None)
        if not rows:
            reason = (
                _unseen_trim(q, observations)
                or note
                or (
                    "No matching auction rows on this read."
                    if observations
                    else ("No identifiable public auction rows on this read.")
                )
            )
            return self.batch(target, doc, "empty", reason, source_total=total)
        status, reason = self.row_coverage(rows)
        return self.batch(target, doc, status, reason, rows=rows, source_total=total)

    def row_coverage(self, rows: tuple[Row, ...]) -> tuple[Status, str]:
        if any(
            c.field == "final_bid_visibility" and c.value == "Hidden"
            for row in rows
            for c in row.claims
        ):
            return "partial", "Final bid Hidden on the public lot."
        if self.key in {"bidcars", "autoauctionhistory"}:
            return "partial", "Public archive appearance. Full history and sale price unverified."
        return "ok", "Identifiable public auction observations."

    def failure(self, target: ReadTarget, doc: Document) -> Batch | None:
        if failed := _page_failure(doc):
            status, reason, action = failed
            return self.batch(target, doc, status, reason, action=action)
        landed_url = doc.final_url
        if self.key == "copart" and self.role(target.url) == "inventory":
            # The inventory redirect adds an ephemeral qId. It never enters input or evidence.
            landed_url = re.sub(r"\?qId=[A-Za-z0-9_-]{1,128}$", "", landed_url)
        if self.key == "cars_bids" and urlsplit(target.url).path.startswith("/search"):
            # The public search appends a per-search identifier via browser history.
            landed_url = re.sub(r"&ss_id=[0-9a-fA-F-]{36}$", "", landed_url)
            if (
                doc.url == target.url
                and self.matches(landed_url)
                and _cab_search_url(landed_url) == _cab_search_url(target.url)
            ):
                return None
            return self.batch(target, doc, "unsupported", "Read landed on a different search.")
        if doc.url != target.url or not self.matches(landed_url):
            return self.batch(target, doc, "unsupported", "Read did not stay on an admitted page.")
        start = urlsplit(target.url).path.rstrip("/")
        landed = urlsplit(landed_url).path.rstrip("/")
        if start != landed and (self.key != "bidcars" or start.casefold() != landed.casefold()):
            return self.batch(
                target, doc, "unsupported", "Read landed on a different auction page."
            )
        return None

    def batch(
        self,
        target: ReadTarget,
        doc: Document,
        status: Status,
        reason: str,
        *,
        rows: tuple[Row, ...] = (),
        action: str | None = None,
        source_total: int | None = None,
    ) -> Batch:
        return Batch(
            rows=rows,
            coverage=(
                Coverage(
                    source=self.key,
                    url=target.url,
                    read_at=doc.fetched_at,
                    status=status,
                    reason=reason,
                    human_action=action,
                    source_total=source_total,
                ),
            ),
        )


def _unseen_trim(q: CarQuery, observations: tuple[Row, ...]) -> str | None:
    """Say so when a trim word no lot title shows emptied the read (--trim E46, 2026-11-26)."""
    if q.trim is None:
        return None
    found = sum(_eligible(q.model_copy(update={"trim": None}), row) for row in observations)
    if not found:
        return None
    lots = "1 lot matches" if found == 1 else f"{found} lots match"
    return f"No lot title shows {q.trim}; {lots} without it."


def _eligible(q: CarQuery, row: Row) -> bool:
    values = {claim.field: claim.value for claim in row.claims}
    # The analysis engine applies numeric, radius and sample filters over named claims.
    if q.kind == "listings":
        closed = q.effective_market == "enthusiast" and q.effective_state == "sold"
        state = values.get("auction_state")
        # Closed listings can report a high bid with its original outcome. It stays ended.
        expected = ("sold", "ended") if closed else (q.effective_state,)
        country = values.get("country")
        if state not in expected or country not in (None, "US") or "listing_url" not in values:
            return False
    if q.kind not in {"history", "listings"}:
        return True
    for field in ("make", "model", "trim", "vin"):
        wanted = getattr(q, field)
        if wanted is not None and str(values.get(field, "")).casefold() != wanted.casefold():
            return False
    if q.years:
        lo, hi = q.years
        year = values.get("year")
        if (
            not isinstance(year, int)
            or (lo is not None and year < lo)
            or (hi is not None and year > hi)
        ):
            return False
    return True


def inventory_slug(raw: str | None) -> str | None:
    if raw is None or not re.fullmatch(_SLUG, raw, re.ASCII) or len(raw) > 40:
        return None
    return raw


def model_slug(raw: str | None) -> str | None:
    """Encode the source path's dashed form for ordinary multiword models."""
    return inventory_slug(raw.replace(" ", "-")) if raw else None


def _cab_search_url(url: str) -> str:
    if match := re.fullmatch(_CAB_MODEL_SEARCH, urlsplit(url).path):
        return f"https://carsandbids.com/search?q={match[1].lower()}+{match[2].lower()}"
    return url
