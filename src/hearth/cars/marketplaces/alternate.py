"""Reserve alternate model spellings only for a generated inventory page that missed."""

from hearth.cars.contracts import Batch, CarQuery, ReadTarget
from hearth.cars.dealers.addresses import Source, targets
from hearth.cars.marketplaces.addresses import search_url

_RETAIL: dict[str, Source] = {"lithia": "lithia", "carmax": "carmax", "carvana": "carvana"}


def alternate_targets(q: CarQuery, batches: tuple[Batch, ...]) -> tuple[ReadTarget, ...]:
    if q.urls or not q.model:
        return ()
    result: list[ReadTarget] = []
    for batch in batches:
        if batch.rows or len(batch.coverage) != 1:
            continue
        read = batch.coverage[0]
        # Transport errors, denied redirects, host policy and walls do not test a spelling.
        if read.status not in {"empty", "partial", "ok", "not_found"} and not (
            read.status == "error" and read.reason.startswith("Publisher")
        ):
            continue
        if retail := _RETAIL.get(read.source):
            result.extend(targets(retail, q, alternate=True))
        elif url := search_url(read.source, q, alternate=True):
            result.append(ReadTarget(source=read.source, url=url, role="inventory"))
    return tuple(result)
