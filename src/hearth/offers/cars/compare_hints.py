"""Resolve compare addresses as a check does, including cards remembered from a search."""

import asyncio
from dataclasses import dataclass
from urllib.parse import urlsplit

from hearth.offers.cars.analysis.fair_subject import address_keys
from hearth.offers.cars.contracts import CarQuery, Provider, ReadTarget
from hearth.offers.cars.inventory_hints import InventoryHint, lookup
from hearth.offers.cars.source_reads import _explicit


@dataclass(frozen=True, slots=True)
class CompareTargets:
    # One target per readable address, in request order; a hint's page stands for its card.
    targets: tuple[ReadTarget, ...]
    hints: dict[str, InventoryHint]
    # Addresses no provider reads and no remembered card covers: left out, not fatal.
    unreadable: tuple[str, ...]


def _remembered(url: str, hint: InventoryHint) -> ReadTarget:
    # The listing's own publisher names the subject; a hint's page supplies its card.
    keys = address_keys(url)
    source = keys[1].partition("/")[0] if len(keys) > 1 else hint.target.source
    return ReadTarget(source=source, url=url, role="detail")


async def compare_targets(q: CarQuery, providers: dict[str, Provider]) -> CompareTargets:
    """Readable addresses as before; others only when an earlier reply listed their card."""
    urls = q.urls or ()
    hints: dict[str, InventoryHint] = {}
    unreadable: list[str] = []
    for url in urls:
        supported = any(p.matches(url) for p in providers.values())
        parts = urlsplit(url)
        # The short TrueCar address is a VIN lead. Prefer an admitted card if we have one.
        short = (
            parts.hostname in {"truecar.com", "www.truecar.com"}
            and parts.path.rstrip("/").count("/") == 3
            and parts.path.startswith("/used-cars-for-sale/listing/")
        )
        if (short or not supported) and (hint := await asyncio.to_thread(lookup, url)):
            hints[url] = hint
        elif not supported:
            unreadable.append(url)
    direct = tuple(url for url in urls if url not in hints and url not in unreadable)
    explicit = iter(_explicit(q.model_copy(update={"urls": direct}), providers))
    targets = tuple(
        _remembered(url, hints[url]) if url in hints else next(explicit)
        for url in urls
        if url not in unreadable
    )
    return CompareTargets(targets, hints, tuple(unreadable))
