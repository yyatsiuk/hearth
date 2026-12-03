"""Compare two independently dated NHTSA observations after the reader collects both."""

from hearth.offers.cars.contracts import Batch, Claim, Row
from hearth.offers.cars.official.investigations import ARCHIVE_URL


def _scope(record: Row) -> tuple[str, ...]:
    ids = {c.field: str(c.value).casefold() for c in record.claims}
    return tuple(ids[k] for k in ("year", "make", "model") if k in ids)


def reconcile_investigations(batches: tuple[Batch, ...]) -> tuple[Batch, ...]:
    """Attach a sourced reconciliation to each model-page count with a matching release."""
    releases: dict[tuple[str, ...], list[Claim]] = {}
    for result in batches:
        for record in result.rows:
            for c in record.claims:
                if c.field == "verified_actions_count" and all(
                    r.source == "nhtsa" and r.url == ARCHIVE_URL for r in c.refs
                ):
                    releases.setdefault(_scope(record), []).append(c)
    if not releases:
        return batches

    def reconcile(record: Row) -> Row:
        extra = []
        scope = _scope(record)
        if len(scope) != 3:
            return record
        for page in record.claims:
            if page.field != "investigations_count" or any(r.source != "nhtsa" for r in page.refs):
                continue
            for release in releases.get(scope, ()):
                same = page.value == release.value
                extra.append(
                    Claim(
                        field="investigation_count_agreement",
                        value="counts agree" if same else "counts differ",
                        qualifier=(
                            f"model page {page.value}, publisher ZIP {release.value}"
                            + (f" ({release.qualifier})" if release.qualifier else "")
                        ),
                        unit=None,
                        refs=(*page.refs, *release.refs),
                    )
                )
        if not extra:
            return record
        return record.model_copy(update={"claims": tuple(dict.fromkeys((*record.claims, *extra)))})

    return tuple(
        b.model_copy(update={"rows": tuple(reconcile(r) for r in b.rows)}) for b in batches
    )
