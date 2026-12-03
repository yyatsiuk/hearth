"""Frozen, serializable counts. Each dataset's coverage records its exact URL and read time."""

from hearth.models import Frozen
from hearth.offers.cars.contracts import Claim, Coverage, Ref, Row


class Component(Frozen):
    name: str
    count: int
    examples: tuple[Claim, ...]


class Year(Frozen):
    year: int
    complaints: int | None
    complaint_source: Ref | None
    recall_source: Ref | None
    lookup_model: str | None
    overview_complaints: int | None
    overview_recalls: int | None
    complaint_conflict: bool
    recall_conflict: bool
    records: int | None
    top: tuple[Component, ...]
    crashes: int | None
    fires: int | None
    injuries: int | None
    deaths: int | None
    recalls: int | None
    do_not_drive: int | None
    park_outside: int | None
    urgent: int | None
    campaigns: tuple[tuple[str, str], ...]
    investigation_source: Ref | None
    investigations: int | None
    bulletins: tuple[Row, ...] = ()
    communications: int | None
    coverage: tuple[Coverage, ...]


class Finding(Frozen):
    year: int
    above_twice_median: bool
    dominant: bool
    component: Component | None
    matching_campaigns: tuple[str, ...] | None


class ProblemReport(Frozen):
    make: str | None
    model: str | None
    focus: int | None
    years: tuple[Year, ...]
    median: float | None
    fewest: tuple[int, ...]
    findings: tuple[Finding, ...]
    notes: tuple[Claim, ...]
    coverage: tuple[Coverage, ...]
    # Requested years no official read reached in this call, and why.
    unreached: tuple[int, ...] = ()
    unreached_reason: str | None = None

    @property
    def has_counts(self) -> bool:
        return any(
            any(
                v is not None
                for v in (
                    r.complaints,
                    r.overview_complaints,
                    r.recalls,
                    r.investigations,
                    r.communications,
                )
            )
            for r in self.years
        )
