"""The category reply: one row per distinct product, the cheapest three, the sources."""

from collections import Counter

from hearth.offers.cars.contracts import _exact_json
from hearth.offers.products.category import CategoryProduct, CategoryReport
from hearth.offers.products.join import _not_read
from hearth.offers.products.owner import READ, THROUGH
from hearth.offers.products.render import _name, _one, _usd, loud_line, owner_hint, stores_line

_VIA = "Through Bing Shopping only, not confirmed on a store page:"


def _header(r: CategoryReport) -> str:
    q = r.query
    asked = " · ".join(
        (
            q.query,
            *q.features,
            *((f"at most {_usd(q.max_price)}",) if q.max_price is not None else ()),
            q.market,
        )
    )
    total, missing = _not_read(r.coverage)
    loud = loud_line(stores_line(total, missing) if missing else "", owner_hint(r.owner_hint))
    return (
        f"{asked}: {loud}{r.offers_read} offers read, {r.matched} with every feature, "
        f"{len(r.products)} distinct products"
    )


def _summary(r: CategoryReport) -> str:
    confirmed = [p for p in r.products if p.confirmed][:3]
    cheapest = "; ".join(f"{p.label} {_usd(p.lowest)} at {p.store}" for p in confirmed)
    partial = " of the stores read" if _not_read(r.coverage)[1] else ""
    parts = [f"{len(r.products)} distinct products match"]
    if cheapest:
        parts.append(f"cheapest on store pages{partial}: {cheapest}")
    return "Summary · " + " · ".join(parts)


def _row(index: int, p: CategoryProduct) -> str:
    name = (
        p.name
        if not p.model_number or p.model_number in p.name.upper()
        else (f"{p.name} ({p.model_number})")
    )
    stores = f"{p.stores} store{'s' if p.stores != 1 else ''}"
    fields = [name, f"{_usd(p.lowest)} at {p.store}", stores, p.condition_note, ", ".join(p.specs)]
    return f"{index}. " + " · ".join(f for f in fields if f) + f" · <{p.url}>"


def render_category(r: CategoryReport) -> str:
    lines = [_header(r)]
    if not r.products:
        lines.append(f"No product with every feature at the stores read for {r.query.query}.")
    else:
        lines.append(_summary(r))
        shown = r.products[: r.query.limit]
        for index, product in enumerate(shown, 1):
            if not product.confirmed and (index == 1 or shown[index - 2].confirmed):
                lines.append(_VIA)
            lines.append(_row(index, product))
        if len(r.products) > len(shown):
            lines.append(f"{len(r.products) - len(shown)} more products in the JSON reply.")
    if r.left_out:
        lines.append("Left out · " + ", ".join(f"{n} {_one(name, n)}" for name, n in r.left_out))
    per_site = Counter(c.source for c in r.coverage if c.status == "ok")
    through = {c.source for c in r.coverage if c.reason.startswith(READ)}
    if per_site:
        names = (f"{_name(s)}{f', {THROUGH}' if s in through else ''}" for s in sorted(per_site))
        lines.append("Sources · " + ", ".join(names))
    lines.extend(f"Note · {note}" for note in r.notes)
    return "\n".join(lines)


def category_json(r: CategoryReport) -> str:
    total, missing = _not_read(r.coverage)
    data = {
        "query": r.query.model_dump(mode="python", exclude_defaults=True),
        "offers_read": r.offers_read,
        "matched": r.matched,
        "stores_asked": total,
        "not_read": [list(item) for item in missing],
        "products": [p.model_dump(mode="python", exclude_none=True) for p in r.products],
        "left_out": dict(r.left_out),
        "sources": [
            {"site": c.source, "url": c.url, "read_at": c.read_at, "status": c.status}
            for c in r.coverage
        ],
        "notes": list(r.notes),
        **({"owner_hint": list(r.owner_hint)} if r.owner_hint else {}),
    }
    return _exact_json(data)
