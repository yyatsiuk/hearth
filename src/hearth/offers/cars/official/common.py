"""Bounded, read-only provider entry points for official records and public menus."""

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal
from urllib.parse import parse_qsl, urlsplit

from hearth.models import Document
from hearth.offers.cars.contracts import Batch, CarQuery, Claim, Coverage, ReadTarget, Ref, Row
from hearth.offers.cars.read_limits import LimitNote, limit_note

type Unit = Literal["USD", "mi", "MPG_US", "percent", "months", "days", "stars", "count", "L"]
type Status = Literal[
    "ok", "partial", "empty", "refused", "error", "not_found", "unsupported", "paywall"
]
type Parser = Callable[[CarQuery, ReadTarget, Document], Batch]
type Selector = Callable[[CarQuery], Iterable[str]]
type Role = Literal["record", "terms"]

_LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9 &().,'+/:-]{0,99}")
_WALL = re.compile(
    r"\b(?:verification failed|verify (?:that )?you are human|checking your browser|"
    r"access denied|complete the security check|just a moment\b)",
    re.I,
)


def label(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not _LABEL.fullmatch(text) or text.casefold() in {
        "null",
        "n/a",
        "not applicable",
        "unknown",
    }:
        return None
    return text


def single_year(q: CarQuery) -> int | None:
    return q.years[0] if q.years and q.years[0] == q.years[1] else None


def matches_model(q: CarQuery, year: str, make: str, model: str) -> bool:
    low, high = q.years or (None, None)
    return (
        (low is None or low <= int(year))
        and (high is None or int(year) <= high)
        and (not q.make or q.make.casefold() == make.casefold())
        and (not q.model or q.model.casefold() == model.casefold())
    )


def parameters(url: str) -> dict[str, str]:
    pairs = parse_qsl(urlsplit(url).query, strict_parsing=True, keep_blank_values=True)
    values = dict(pairs)
    if len(values) != len(pairs) or any(not v for v in values.values()):
        raise ValueError("Ambiguous parameters")
    return values


def ref(t: ReadTarget, doc: Document, where: str, published: date | None = None) -> Ref:
    return Ref(
        source=t.source, url=t.url, read_at=doc.fetched_at, locator=where, published_on=published
    )


def claim(
    r: Ref,
    field: str,
    value: str | int | Decimal,
    unit: Unit | None = None,
    qualifier: str | None = None,
) -> Claim:
    return Claim(field=field, value=value, unit=unit, refs=(r,), qualifier=qualifier)


def row(r: Ref, key: str, claims: Iterable[Claim]) -> Row:
    return Row(key=f"{r.source}/{key}", kind="record", refs=(r,), claims=tuple(claims))


def batch(
    t: ReadTarget,
    doc: Document,
    rows: Iterable[Row] = (),
    *,
    reason: str = "",
    status: Status = "ok",
    total: int | None = None,
    followups: tuple[ReadTarget, ...] = (),
) -> Batch:
    coverage = Coverage(
        source=t.source,
        url=t.url,
        read_at=doc.fetched_at,
        status=status,
        reason=reason,
        source_total=total,
        human_action="Open this public page in your browser."
        if status in {"refused", "paywall"}
        else None,
    )
    return Batch(rows=tuple(rows), coverage=(coverage,), followups=followups)


class HistoryTarget(ReadTarget):
    """Keep a model/topic selector with the actual provider target, including EPA menu IDs."""

    query: CarQuery
    original: ReadTarget


def history_target(q: CarQuery, target: ReadTarget) -> HistoryTarget:
    return HistoryTarget(
        query=q, original=target, source=target.source, url=target.url, role=target.role
    )


class DecodedTarget(ReadTarget):
    """Carry the verified model selector from the VIN decode to its model-level followup."""

    decoded: CarQuery
    original_target: ReadTarget
    vin: str
    identity: Ref
    observations: tuple[Claim, ...]


def decoded_target(
    target: ReadTarget, query: CarQuery, vin: str, identity: Ref, observations: tuple[Claim, ...]
) -> DecodedTarget:
    return DecodedTarget(
        source=target.source,
        url=target.url,
        role=target.role,
        original_target=target,
        decoded=query,
        vin=vin,
        identity=identity,
        observations=observations,
    )


def record_query(q: CarQuery, target: ReadTarget) -> CarQuery:
    """Also used by the reader before preparing a VIN-selected investigation archive."""
    if q.kind == "history" and isinstance(target, HistoryTarget):
        return record_query(target.query, target.original)
    if q.kind != "facts" or not q.vin or target.source == "vpic":
        return q
    if isinstance(target, DecodedTarget) and target.vin == q.vin:
        return target.decoded
    raise ValueError("An official VIN decode must precede a model-level record")


def _limited(target: ReadTarget, doc: Document, note: LimitNote) -> Batch:
    """A rate limit or a proxy 407 (read_limits.py): its own coverage wording and next step."""
    limited = batch(target, doc, status=note.status, reason=note.reason)
    coverage = limited.coverage[0].model_copy(update={"human_action": note.action})
    return limited.model_copy(update={"coverage": (coverage,)})


def _unavailable(target: ReadTarget, doc: Document) -> Batch | None:  # noqa: PLR0911 - one per outcome
    if note := limit_note(doc):
        return _limited(target, doc, note)
    if doc.status in {"blocked", "login_wall", "consent_wall"} or doc.http_status in {401, 403}:
        return batch(target, doc, status="refused", reason="The publisher refused this read.")
    if not doc.ok or (doc.http_status is not None and doc.http_status >= 400):
        status: Status = "unsupported" if doc.status == "unsupported" else "error"
        return batch(
            target,
            doc,
            status="not_found" if doc.status == "not_found" else status,
            reason="The requested public record was unavailable.",
        )
    if "paywall" in " ".join(doc.diagnostics.warnings).lower():
        return batch(target, doc, status="paywall", reason="The publisher requires paid access.")
    if _WALL.search(doc.title or "") or (len(doc.markdown) < 4000 and _WALL.search(doc.markdown)):
        return batch(
            target, doc, status="refused", reason="The publisher displayed a verification wall."
        )
    if doc.url != target.url or doc.final_url != target.url:
        return batch(
            target,
            doc,
            status="partial",
            reason="The read did not retain the exact selected record URL.",
        )
    return None


@dataclass(frozen=True)
class RecordSource:
    key: str
    accepts: Callable[[str], bool]
    select: Selector
    read: Parser
    role: Role = "record"

    def matches(self, url: str) -> bool:
        if not url.isascii() or re.search(r"[\x00-\x20\x7f\\]", url):
            return False
        try:
            return url.startswith("https://") and self.accepts(url)
        except ValueError:
            return False

    def targets(self, q: CarQuery) -> tuple[ReadTarget, ...]:
        if q.kind == "facts" and q.vin and self.key != "vpic":
            return ()
        urls = q.urls or self.select(q)
        return tuple(
            ReadTarget(source=self.key, url=u, role=self.role) for u in urls if self.matches(u)
        )

    def parse(self, q: CarQuery, target: ReadTarget, doc: Document) -> Batch:
        if target.source != self.key or not self.matches(target.url):
            return batch(
                target, doc, status="unsupported", reason="Outside the selected record forms."
            )
        if failure := _unavailable(target, doc):
            return failure
        if (
            q.kind == "facts"
            and q.vin
            and self.key != "vpic"
            and not isinstance(target, DecodedTarget)
        ):
            return batch(
                target,
                doc,
                status="partial",
                reason="Supply a matching vPIC URL or use the VIN alone to verify the model.",
            )
        try:
            return self._scoped(q, target, doc)
        except (ValueError, RecursionError):
            # Deserialization exceptions can quote private fields in otherwise public records.
            return batch(
                target,
                doc,
                status="partial",
                reason="Incomplete or mismatched record. Check the vehicle selector and source.",
            )

    def _scoped(self, q: CarQuery, target: ReadTarget, doc: Document) -> Batch:
        if q.kind == "history" and isinstance(target, HistoryTarget):
            result = self.parse(target.query, target.original, doc)
            next_reads = tuple(history_target(target.query, t) for t in result.followups)
            return result.model_copy(update={"followups": next_reads})
        scoped = record_query(q, target)
        parsed = self.read(scoped, target, doc)
        if isinstance(target, DecodedTarget):
            rows = tuple(
                r.model_copy(update={"refs": (*r.refs, target.identity)}) for r in parsed.rows
            )
            followups = tuple(
                decoded_target(u, scoped, target.vin, target.identity, target.observations)
                for u in parsed.followups
            )
            return parsed.model_copy(update={"rows": rows, "followups": followups})
        return parsed
