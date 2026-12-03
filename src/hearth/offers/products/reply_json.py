"""The product reply as compact JSON: each page read once, offers point at it by index.

A field the page did not state is left out of the offer and named in its `not_stated`.
Prices keep their exact decimals, as the car reply serializes them.
"""

from typing import Any

from hearth.offers.cars.contracts import _exact_json
from hearth.offers.products.contracts import Offer, ProductReport


def _offer(offer: Offer, sources: dict[str, int]) -> dict[str, Any]:
    row = offer.listing
    fields: dict[str, Any] = {
        "store": row.store,
        "price": row.price,
        "title": row.title,
        "url": row.url,
        "src": sources.get(row.ref.url),
        "at": row.ref.locator,
        "via": row.via,
        "owner_browser": row.owner or None,
        "price_label": row.price_label,
        "price_range": row.price_range or None,
        "sale": row.sale or None,
        "regular": row.regular,
        "regular_label": row.regular_label,
        "sale_end": row.sale_end,
        "condition": row.condition,
        "condition_text": row.condition_text,
        "stock": row.stock,
        "stock_where": row.stock_where,
        "shipping": row.shipping,
        "sold_by": row.sold_by,
        "membership": row.membership,
        "list_price": row.list_price,
        "ids": dict(row.ids) or None,
        "variant": dict(offer.variant) or None,
        "flags": list(offer.flags) or None,
        "note": offer.note,
        "unconfirmed_reason": offer.unconfirmed_reason,
        "also_via": list(offer.also_via) or None,
        "not_stated": list(offer.not_stated) or None,
    }
    return {key: value for key, value in fields.items() if value is not None}


def report_json(r: ProductReport) -> str:
    coverage = [
        {
            "site": c.source,
            "url": c.url,
            "read_at": c.read_at,
            "status": c.status,
            "reason": c.reason,
        }
        for c in r.coverage
    ]
    index = {c.url: i for i, c in enumerate(r.coverage)}
    data = {
        "query": r.query.model_dump(mode="python", exclude_defaults=True),
        "searched": list(r.searched),
        **({"owner_hint": list(r.owner_hint)} if r.owner_hint else {}),
        "second_stores": r.second_stores,
        "second_skipped": r.second_skipped,
        "offers_read": r.offers_read,
        "products": r.products,
        "matched": r.matched,
        "stores": r.stores,
        "summary": r.summary.model_dump(mode="python", exclude_none=True) if r.summary else None,
        "offers": [_offer(o, index) for o in r.offers],
        "variants": [v.model_dump(mode="python") for v in r.variants],
        "left_out": dict(r.left_out),
        "per_site": {
            s.source: {"read": s.read, "matched": s.matched}
            | ({"owner_browser": True} if s.owner else {})
            | ({"price_range_only": s.ranges} if s.ranges else {})
            | ({"condition_unstated": s.unstated_condition} if s.unstated_condition else {})
            | ({"unconfirmed_terms": s.unconfirmed_terms} if s.unconfirmed_terms else {})
            for s in r.sources
        },
        "sources": coverage,
        "notes": list(r.notes),
    }
    return _exact_json(data)
