"""Enrich only an identified vehicle card, and follow only a VIN-labelled archive link."""

import re
from dataclasses import dataclass
from urllib.parse import urljoin

from hearth.models import Document
from hearth.offers.cars.analysis.evidence import identity as vehicle_vin
from hearth.offers.cars.contracts import Batch, CarQuery, Provider, ReadTarget, Row
from hearth.offers.cars.marketplaces.addresses import address
from hearth.offers.cars.marketplaces.cards import cards, lines
from hearth.offers.cars.marketplaces.facts import text_parts, vins
from hearth.offers.cars.official.common import claim
from hearth.offers.cars.vin import join_vin

ARCHIVE_DIRECTORY = "https://autoauctionhistory.com/"
_USE = re.compile(
    r"(?:Use type|Vehicle use|Prior use):\s*(personal|commercial|fleet|rental|lease)", re.I
)
_SERVICE = re.compile(r"(\d{1,3}) service records?(?: reported)?", re.I)
_OPEN = re.compile(r"([1-9]\d?) open (?:safety )?recalls?", re.I)


def _extras(q: CarQuery, row: Row, doc: Document) -> Row:
    if row.kind != "listing" or not row.refs:
        return row
    identity = {str(c.value) for c in row.claims if c.field == "vin"}
    if len(identity) != 1:
        return row
    scoped = [text_parts(card.details) for card in cards(lines(doc.markdown), q)]
    matches = [part for part in scoped if vins(part) == identity]
    if len(matches) != 1:
        return row
    extra = []
    for text in matches[0]:
        r = row.refs[0].model_copy(update={"locator": row.refs[0].locator + " · listing history"})
        if m := _USE.fullmatch(text):
            extra.append(claim(r, "use_type", m[1].lower()))
        if m := _SERVICE.fullmatch(text):
            extra.append(claim(r, "service_records_label", m[0]))
        if m := _OPEN.fullmatch(text):
            extra.append(claim(r, "reported_open_recalls", int(m[1]), "count", "listing reports"))
    return row.model_copy(update={"claims": tuple(dict.fromkeys((*row.claims, *extra)))})


@dataclass(frozen=True)
class HistoryPage:
    provider: Provider

    @property
    def key(self) -> str:
        return self.provider.key

    def targets(self, q: CarQuery) -> tuple[ReadTarget, ...]:
        return self.provider.targets(q)

    def matches(self, url: str) -> bool:
        return self.provider.matches(url)

    def parse(self, q: CarQuery, target: ReadTarget, doc: Document) -> Batch:
        b = self.provider.parse(q, target, doc)
        if not b.coverage or any(c.status not in {"ok", "partial", "empty"} for c in b.coverage):
            return b
        # These detail parsers can take the VIN from the requested route. A history
        # join needs the publisher to confirm it on the subject, before recommendations.
        if b.rows and self.key in {"truecar", "autolist"}:
            route = address(self.key, doc.final_url)
            if route and route.listing_id:
                subject = next(cards(lines(doc.markdown), q), None)
                if not subject or vins(text_parts(subject.details)) != {route.listing_id}:
                    reason = "The subject listing did not show the VIN in the requested address."
                    coverage = tuple(
                        c.model_copy(update={"status": "partial", "reason": reason})
                        for c in b.coverage
                    )
                    return b.model_copy(update={"rows": (), "coverage": coverage})
        if target.url == doc.final_url == ARCHIVE_DIRECTORY and q.vin and join_vin(q.vin):
            # Directory entries are leads only; require the VIN again in the detail parser.
            links = (
                urljoin(target.url, href)
                for label, href in re.findall(
                    r"\[([^\]\n]{1,160})\]\((https?://[^\s)]+|/[^\s)]*)\)", doc.markdown
                )
                if re.search(rf"(?<![A-Z0-9]){q.vin}(?![A-Z0-9])", label, re.I)
            )
            follow = tuple(
                dict.fromkeys(
                    ReadTarget(source=self.key, url=u, role="record")
                    for u in links
                    if u != ARCHIVE_DIRECTORY and self.matches(u)
                )
            )
            return b.model_copy(update={"followups": follow[:1]})
        if (
            q.vin
            and join_vin(q.vin)
            and self.key == "cars_bids"
            and (target.url == f"https://carsandbids.com/search?q={q.vin.lower()}")
        ):
            # A result card can omit its VIN. Only follow a unique parsed auction card.
            candidates = self.provider.parse(q.model_copy(update={"vin": None}), target, doc)
            auction_urls = {
                str(c.value)
                for r in candidates.rows
                for c in r.claims
                if c.field == "listing_url" and self.matches(str(c.value))
            }
            if len(auction_urls) == 1:
                detail = ReadTarget(source=self.key, url=auction_urls.pop(), role="detail")
                return b.model_copy(update={"followups": (detail,)})
        # Only an unambiguous subject can contribute badges. Avoid re-scanning the entire
        # inventory for each unrelated car when a public VIN index returns many offers.
        if len(b.rows) > 1 and not q.vin:
            return b
        return b.model_copy(
            update={
                "rows": tuple(
                    _extras(q, r, doc)
                    if not q.vin or vehicle_vin(r, checksum=False) == q.vin
                    else r
                    for r in b.rows
                )
            }
        )
