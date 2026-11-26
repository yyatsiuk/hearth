"""Reserve one more read only for a generated inventory page that missed.

A variant label (CR-V Hybrid) retries the base model, whose rows the listing filter narrows to
the variant; any other label retries its other spelling.
"""

from hearth.cars.contracts import Batch, CarQuery, ReadTarget
from hearth.cars.dealers.addresses import Source, targets
from hearth.cars.marketplaces.addresses import search_url
from hearth.cars.marketplaces.listings import for_vehicle
from hearth.cars.model_variants import base_note, base_query

_RETAIL: dict[str, Source] = {"lithia": "lithia", "carmax": "carmax", "carvana": "carvana"}


def retry_scope(q: CarQuery) -> CarQuery:
    """The query the retry reads and parses with: the base model for a variant label."""
    return base_query(q) or q


def _missed(q: CarQuery, batch: Batch) -> str | None:
    if len(batch.coverage) != 1 or any(for_vehicle(q, row) for row in batch.rows):
        return None
    read = batch.coverage[0]
    # Transport errors, denied redirects, host policy and walls do not test a spelling.
    if read.status not in {"empty", "partial", "ok", "not_found"} and not (
        read.status == "error" and read.reason.startswith("Publisher")
    ):
        return None
    return read.source


def alternate_targets(q: CarQuery, batches: tuple[Batch, ...]) -> tuple[ReadTarget, ...]:
    if q.urls or not q.model:
        return ()
    base = base_query(q)
    # The host cap leaves one retry per source. Every source has another spelling of a
    # variant label (crvhybrid, cr-v-hybrid), so the base model takes that slot.
    scope, alternate = (base, False) if base else (q, True)
    result: list[ReadTarget] = []
    for batch in batches:
        if (source := _missed(q, batch)) is None:
            continue
        if retail := _RETAIL.get(source):
            result.extend(targets(retail, scope, alternate=alternate))
        elif url := search_url(source, scope, alternate=alternate):
            result.append(ReadTarget(source=source, url=url, role="inventory"))
    return tuple(result)


def base_receipts(q: CarQuery, batches: tuple[Batch, ...]) -> tuple[Batch, ...]:
    """Name the base-model pages on the receipts of a variant label's retries."""
    if not q.model or (note := base_note(q.model)) is None:
        return batches
    return tuple(
        batch.model_copy(
            update={
                "coverage": tuple(
                    c.model_copy(update={"reason": f"{note}. {c.reason}".strip()})
                    for c in batch.coverage
                )
            }
        )
        for batch in batches
    )
