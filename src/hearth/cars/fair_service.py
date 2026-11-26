"""Schedule evidence for an active asking-price verdict."""

import asyncio

from hearth.cars.analysis import analyze, subjects
from hearth.cars.analysis.evidence import refs, sourced
from hearth.cars.analysis.fair_subject import caller_subject, missing, resolve_fair
from hearth.cars.analysis.offer_identity import offer_groups
from hearth.cars.contracts import CarQuery, ReadTarget, Report, Row
from hearth.cars.inventory_hints import InventoryHint, lookup
from hearth.cars.service import CarArgumentError, _MarketReads, _named_market, _vin_market


def _target(reads: _MarketReads, url: str, *, subject: bool) -> ReadTarget | None:
    provider = next((p for p in reads.providers.values() if p.matches(url)), None)
    if provider is None:
        return None
    target = ReadTarget(source=provider.key, url=url, role="subject" if subject else "record")
    if subjects.inventory(target):
        return target.model_copy(update={"role": "inventory"})
    return target


def _hint_scope(q: CarQuery, hint: InventoryHint) -> CarQuery:
    return q.model_copy(
        update={
            "make": q.make or hint.make,
            "model": q.model or hint.model,
            "years": q.years or (hint.year, hint.year),
            "zip": q.zip or hint.zip,
        }
    )


def _message(reads: _MarketReads, text: str, row: Row | None = None) -> Report:
    rows = (row,) if row is not None else ()
    return Report(
        rows=rows,
        eligible=len(rows),
        shown=len(rows),
        excluded=(),
        sources=refs(rows),
        coverage=tuple(dict.fromkeys(c for batch in reads.batches for c in batch.coverage)),
        message=text,
    )


def _missing_fields(reads: _MarketReads, fields: tuple[str, ...], row: Row | None = None) -> Report:
    reason = ", ".join(fields)
    if row is not None and row.refs:
        claim = sourced("verdict_reason", reason, row.refs)
        row = row.model_copy(update={"claims": (*row.claims, claim)})
    return _message(reads, f"Missing subject fields · {reason}.", row)


async def _search_page(q: CarQuery, reads: _MarketReads, target: ReadTarget) -> Report:
    await reads.extend(q, (target,))
    rows = tuple(
        row for batch in reads.batches for row in batch.rows if row.kind in {"listing", "lot"}
    )
    next_step = "A verdict needs one listing, a VIN or attributes."
    if not rows and any(
        c.status in {"refused", "paywall", "error", "unsupported", "skipped"}
        for batch in reads.batches
        for c in batch.coverage
    ):
        return _message(reads, f"The search page could not be read. {next_step}")
    total = len(offer_groups(rows))
    return _message(reads, f"This address is a search page with {total:,} cars. {next_step}")


async def _comparables(
    q: CarQuery, reads: _MarketReads, selector: subjects.Selector, row: Row
) -> None:
    hint = subjects.search(q, selector, row, wide=True)
    if hint is None:
        return
    targets = subjects.sources(hint, selector, reads.providers, finding=bool(missing(row)))
    await reads.extend(hint, targets)


async def _named_reads(
    q: CarQuery,
    reads: _MarketReads,
    detail: ReadTarget | None,
    extras: tuple[ReadTarget, ...],
    hint: InventoryHint | None,
) -> None:
    if detail is not None and hint is None:
        await _named_market(q, reads, (detail, *extras))
        return
    if detail is not None:
        await reads.extend(q, (detail,))
    await reads.extend(q, extras)
    if hint is not None:
        provider = reads.providers.get(hint.target.source)
        if provider is not None and provider.matches(hint.target.url):
            await reads.extend(q, (hint.target,))


def _sample_scope(q: CarQuery) -> CarQuery:
    """An exact price argument supplies the subject's ask, not a comparable price filter."""
    if q.price_usd and q.price_usd[0] == q.price_usd[1]:
        return q.model_copy(update={"price_usd": None})
    return q


async def research_fair(q: CarQuery, reads: _MarketReads) -> Report:
    first, *other = q.urls or (None,)
    detail = _target(reads, first, subject=True) if first else None
    if detail is not None and detail.role == "inventory" and not q.vin:
        return await _search_page(q, reads, detail)

    extras = []
    for index, url in enumerate(other, start=2):
        if (target := _target(reads, url, subject=False)) is None:
            raise CarArgumentError(f"urls[{index}] must be a supported public car source page.")
        extras.append(target)
    hint = await asyncio.to_thread(lookup, first) if first else None
    scope = _hint_scope(q, hint) if hint is not None else q
    if first:
        await _named_reads(scope, reads, detail, tuple(extras), hint)
    elif q.vin:
        await _vin_market(scope, reads)
    elif fields := missing(caller_subject(q)):
        return _missing_fields(reads, fields)

    row = resolve_fair(q, detail, reads.batches)
    if row.kind == "lot":
        return analyze(q, reads.batches, selected=(row,))
    if not any(target.role == "inventory" for target in extras):
        await _comparables(scope, reads, subjects.Selector(detail, q.vin), row)
        row = resolve_fair(q, detail, reads.batches)
    if fields := missing(row):
        return _missing_fields(reads, fields, row if row.key != "caller/subject" else None)
    return analyze(_sample_scope(scope), reads.batches, selected=(row,))
