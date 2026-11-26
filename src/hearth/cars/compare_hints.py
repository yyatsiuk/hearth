"""Resolve compare addresses as a check does, including cards remembered from a search."""

import asyncio

from hearth.cars.analysis.fair_subject import address_keys
from hearth.cars.contracts import CarQuery, Provider, ReadTarget
from hearth.cars.inventory_hints import InventoryHint, lookup
from hearth.cars.source_reads import CarArgumentError, _explicit


def _remembered(url: str, hint: InventoryHint) -> ReadTarget:
    # The listing's own publisher names the subject; a hint's page supplies its card.
    keys = address_keys(url)
    source = keys[1].partition("/")[0] if len(keys) > 1 else hint.target.source
    return ReadTarget(source=source, url=url, role="detail")


async def compare_targets(
    q: CarQuery, providers: dict[str, Provider]
) -> tuple[tuple[ReadTarget, ...], dict[str, InventoryHint]]:
    """Readable addresses as before; others only when an earlier reply listed their card."""
    urls = q.urls or ()
    hints: dict[str, InventoryHint] = {}
    for index, url in enumerate(urls):
        if any(p.matches(url) for p in providers.values()):
            continue
        if (hint := await asyncio.to_thread(lookup, url)) is None:
            raise CarArgumentError(f"urls[{index + 1}] must be a supported public car source page.")
        hints[url] = hint
    readable = q.model_copy(update={"urls": tuple(url for url in urls if url not in hints)})
    explicit = iter(_explicit(readable, providers))
    targets = tuple(
        _remembered(url, hints[url]) if url in hints else next(explicit) for url in urls
    )
    return targets, hints
