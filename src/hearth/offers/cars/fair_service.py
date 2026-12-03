"""Schedule evidence for an active asking-price verdict."""

import asyncio
from collections import Counter

from hearth.offers.cars.analysis import analyze, subjects
from hearth.offers.cars.analysis.evidence import (
    exact_miles,
    identity,
    label,
    model_year,
    refs,
    sourced,
)
from hearth.offers.cars.analysis.fair_subject import caller_subject, missing, resolve_fair
from hearth.offers.cars.analysis.offer_identity import model_key, offer_groups
from hearth.offers.cars.analysis.tiered import fitted_market, fitted_quote
from hearth.offers.cars.contracts import CarArgumentError, CarQuery, ReadTarget, Report, Row
from hearth.offers.cars.geo import nearest_zip
from hearth.offers.cars.inventory_hints import InventoryHint, hint_scope, lookup
from hearth.offers.cars.market_reads import _MarketReads, _named_market, _vin_market


def _target(reads: _MarketReads, url: str, *, subject: bool) -> ReadTarget | None:
    provider = next((p for p in reads.providers.values() if p.matches(url)), None)
    if provider is None:
        return None
    target = ReadTarget(source=provider.key, url=url, role="subject" if subject else "record")
    if subjects.inventory(target):
        return target.model_copy(update={"role": "inventory"})
    return target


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
    finding = bool(missing(row))
    # A variant label (CR-V Hybrid) reads its base model's pages first, then one retry.
    await reads.search(
        hint, lambda scope: subjects.sources(scope, selector, reads.providers, finding=finding)
    )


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


def _compatible_subject(a: Row, b: Row) -> bool:
    return bool(
        (vin := identity(a))
        and vin == identity(b)
        and model_key(a) == model_key(b)
        and model_year(a) == model_year(b)
        and exact_miles(a) in {None, exact_miles(b)}
    )


async def research_fair(q: CarQuery, reads: _MarketReads, *, subject: Row | None = None) -> Report:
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
    scope = hint_scope(q, hint) if hint is not None else q
    if subject and subjects.origin(scope, subject) is None and (city := label(subject, "location")):
        scope = scope.model_copy(update={"zip": nearest_zip(city)})
    if first and subject is None:
        await _named_reads(scope, reads, detail, tuple(extras), hint)
    elif q.vin and subject is None:
        await _vin_market(scope, reads)
    elif subject is None and (fields := missing(caller_subject(q))):
        return _missing_fields(reads, fields)

    row = subject or resolve_fair(q, detail, reads.batches)
    if row.kind == "lot":
        return analyze(q, reads.batches, selected=(row,))
    if not any(target.role == "inventory" for target in extras):
        await _comparables(scope, reads, subjects.Selector(detail, q.vin), row)
        resolved = resolve_fair(q, detail, reads.batches)
        if subject is None or (
            not missing(resolved) and missing(subject) and _compatible_subject(subject, resolved)
        ):
            row = resolved
    return _quote(_sample_scope(scope), reads, row, allow_unlocalized=subject is not None)


def _quote(q: CarQuery, reads: _MarketReads, row: Row, *, allow_unlocalized: bool) -> Report:
    fields = missing(row)
    missing_ask = fields == ("asking price",)
    if missing_ask or (not fields and allow_unlocalized and subjects.origin(q, row) is None):
        peers = tuple(r for batch in reads.batches for r in batch.rows)
        if fit := fitted_market(q, (row,), peers, Counter(), allow_unlocalized=True):
            row = fitted_quote(row, fit)
            if not fields:
                return _message(reads, "", row)
    if fields:
        return _missing_fields(reads, fields, row if row.key != "caller/subject" else None)
    return analyze(q, reads.batches, selected=(row,))
