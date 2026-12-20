"""One product call: read each store's search page, settle a few rows, join the offers."""

import asyncio
import logging
import re
from collections.abc import Mapping

from hearth.models import Document
from hearth.offers.cars.contracts import Coverage, Read, ReadTarget
from hearth.offers.cars.read_limits import limit_note
from hearth.offers.cars.scheduler import _SPACING_S, _Queue, host_key
from hearth.offers.cars.source_reads import _coverage, wall_status
from hearth.offers.products.contracts import Listing, ProductPage, ProductReport
from hearth.offers.products.identity import classify
from hearth.offers.products.join import assemble
from hearth.offers.products.owner import READ, OwnerShops, hint
from hearth.offers.products.owner_reads import owner_pages, owner_searches
from hearth.offers.products.product_page import refine
from hearth.offers.products.query import ProductQuery
from hearth.offers.products.shops import SHOPS, Shop
from hearth.offers.products.stock import stock_reasons
from hearth.offers.products.variants import condition, feature_dimension, missing_feature, variant
from hearth.offers.products.wording import wordings

log = logging.getLogger(__name__)
Searched = tuple[list[Listing], list[Coverage], list[tuple[ReadTarget, Document | None, Coverage]]]
# Six search pages, six with the second wording, then product pages for the few rows a card
# leaves undecided; the queue still reads a store at most twice in a call.
_READ_CAP = 15
_DETAIL_CAP = 3
_READ_DEADLINE_S = 45.0
_CALL_DEADLINE_S = 110.0
# A product page is only worth starting while a slow one (Target took 20-78 s) can finish.
_DETAIL_ROOM_S = 40.0
# A second wording is only worth starting while its pages and a product page can still finish.
_SECOND_ROOM_S = 50.0
_SECOND = "Second wording: "
_BOT_CHECK = re.compile(
    r"robot or human|press (?:&|and) hold|confirm you are (?:a )?human|pardon our interruption|"
    r"access to this page has been denied|are you a robot",
    re.I,
)
_FAILURES = {
    "timeout": "read timed out",
    "error_page": "error page",
    "network": "network error",
    "dns": "host did not resolve",
    "policy": "denied by policy",
}


def _failure(doc: Document) -> str:
    if "host admission" in (doc.error or ""):
        return "waited for host admission"
    kind = doc.block.kind if doc.block else ""
    return _FAILURES.get(kind, "read failed")


_NO_RESULTS = re.compile(
    r"\b(?:we have found|found|showing) 0 (?:items|results|products)\b|\b0 results for\b|"
    r"\bno results for\b|\bdid not match any products\b",
    re.I,
)
# The page's own "Ship to <ZIP>", withheld by the reader before it reaches here (own_place.py).
_SHIP_TO = re.compile(r"\bShip to\s+(?:\d{5}\b|\\?\[the reader's own place is withheld)")
# Walmart's page data: the location it picked ("intent":"SHIPPING","postalCode":"<ZIP>").
_POSTAL = re.compile(r'"intent":"[A-Z]+","postalCode":"(\d{5})"')


async def _one(
    queue: _Queue, read: Read, target: ReadTarget, host: str
) -> tuple[Document | None, Coverage]:
    loop = asyncio.get_running_loop()
    if host in queue.started:
        await asyncio.sleep(max(0.0, queue.started[host] + _SPACING_S - loop.time()))
    queue.started[host] = loop.time()
    try:
        async with asyncio.timeout(min(_READ_DEADLINE_S, max(1.0, queue.deadline - loop.time()))):
            doc = await read(target)
    except TimeoutError:
        return None, _coverage(target, "error", "Public read reached its deadline.").coverage[0]
    except Exception as exc:
        # Reader errors can carry page text or private URL parameters; log only the kind.
        log.warning("Product read for %s failed (%s)", target.source, type(exc).__name__)
        return None, _coverage(target, "error", "Public read failed.").coverage[0]
    return _outcome(queue, target, host, doc)


def _outcome(
    queue: _Queue, target: ReadTarget, host: str, doc: Document
) -> tuple[Document | None, Coverage]:
    code = f" (HTTP {doc.http_status})" if doc.http_status else ""
    if note := limit_note(doc):
        if note.status == "refused":  # a rate limit ends this store for the call, as a refusal does
            queue.stopped.update((target.source, host))
        reason = doc.meta.get("remembered_refusal") or note.reason
        return None, _coverage(target, note.status, reason, doc.fetched_at, note.action).coverage[0]
    if wall := wall_status(doc):
        # A refusal ends this store for the call; the daemon's memory keeps it ten minutes.
        queue.stopped.update((target.source, host))
        check = f" with a {doc.block.kind} check" if doc.block and doc.http_status == 200 else code
        reason = doc.meta.get("remembered_refusal") or f"Public source refused this read{check}."
        return None, _coverage(target, wall, reason, doc.fetched_at).coverage[0]
    if doc.ok and _BOT_CHECK.search(f"{doc.title or ''}\n{doc.markdown[:600]}"):
        # A page that answers 200 with a bot check is a refusal, never content.
        queue.stopped.update((target.source, host))
        reason = "Public source refused this read with a bot check page."
        return None, _coverage(target, "refused", reason, doc.fetched_at).coverage[0]
    if not doc.ok:
        failed = _coverage(
            target, "error", f"Public read failed: {_failure(doc)}{code}.", doc.fetched_at
        )
        if doc.status == "not_found":
            failed = _coverage(target, "not_found", f"Page unavailable{code}.", doc.fetched_at)
        return None, failed.coverage[0]
    return doc, _coverage(target, "empty", "", doc.fetched_at).coverage[0]


async def _stage(
    queue: _Queue, read: Read, targets: tuple[ReadTarget, ...]
) -> list[tuple[ReadTarget, Document | None, Coverage]]:
    """Two hosts at a time, each host spaced and capped as a car call is (cars/scheduler.py)."""
    done: list[tuple[ReadTarget, Document | None, Coverage]] = []
    pending = list(targets)
    while pending:
        wave: list[tuple[ReadTarget, str]] = []
        rest: list[ReadTarget] = []
        for target in pending:
            host = host_key(target.url)
            if len(wave) == 2 or any(h == host for _, h in wave):
                rest.append(target)
            elif skipped := queue.reserve(target, host, _READ_CAP):
                done.append((target, None, skipped.coverage[0]))
            else:
                wave.append((target, host))
        results = await asyncio.gather(*(_one(queue, read, t, h) for t, h in wave))
        done.extend((t, doc, cov) for (t, _), (doc, cov) in zip(wave, results, strict=True))
        pending = rest
    return done


def _parsed(
    shop: Shop, doc: Document | None, coverage: Coverage
) -> tuple[tuple[Listing, ...], Coverage]:
    if doc is None:
        return (), coverage
    page = doc if isinstance(doc, ProductPage) else ProductPage(**doc.model_dump())
    try:
        rows = shop.parse(page)
    except (ValueError, TypeError, KeyError) as exc:
        log.warning("Product rows for %s could not be parsed (%s)", shop.key, type(exc).__name__)
        rows = ()
    if rows:
        return rows, coverage.model_copy(update={"status": "ok", "reason": f"{len(rows)} offers."})
    reason = "No offer cards on the page." if page.cards or page.state else "No readable cards."
    if _NO_RESULTS.search(page.markdown):
        reason = "The store found no results."
    return (), coverage.model_copy(update={"reason": reason})


def _undecided(q: ProductQuery, row: Listing) -> bool:
    """A row that is the asked model but whose card does not show an asked variant."""
    stated = condition(row)
    used = stated in {"refurbished", "open box", "used"}
    if classify(q, row)[0] != "match" or (stated and used != (q.market == "used")):
        return False
    dims = dict(variant(q, row))
    feature = missing_feature(q, row, tuple(dims.items()))
    dimension = feature_dimension(feature) if feature else None
    return (dimension is not None and dimension not in dims) or (
        not feature and (row.price_range or stated is None)
    )


def _page_url(shop: Shop, row: Listing, owner: OwnerShops | None) -> str | None:
    """A row read through the user's browser has its product page read that way too."""
    if row.owner:
        return owner.page_target(shop, row.url) if owner else None
    return row.url if shop.product_url(row.url) else None


def _details(
    q: ProductQuery,
    rows: tuple[Listing, ...],
    shops: Mapping[str, Shop],
    owner: OwnerShops | None = None,
) -> tuple[tuple[ReadTarget, Listing], ...]:
    picked: dict[str, tuple[ReadTarget, Listing]] = {}
    for row in sorted(rows, key=lambda r: r.price):
        shop = shops.get(row.source)
        if shop is None or not shop.product_pages or row.source in picked:
            continue
        if _undecided(q, row) and (url := _page_url(shop, row, owner)):
            picked[row.source] = (ReadTarget(source=row.source, url=url, role="detail"), row)
        if len(picked) >= _DETAIL_CAP:
            break
    return tuple(picked.values())


def _chosen(target: ReadTarget, doc: Document | None) -> str | None:
    """The store whose page chose a ZIP for itself: Target's "Ship to", Walmart's page data.

    The ZIP comes from the reader's network location, so the reply names the store and never
    the digits (2026-11-26: a reply is read by an agent; a location is not page content).
    """
    if doc is None:
        return None
    data = doc.state if isinstance(doc, ProductPage) else ()
    if _SHIP_TO.search(doc.markdown) or any(_POSTAL.search(text) for text in data):
        return SHOPS[target.source].name
    return None


def notes(
    destination: str | None,
    docs: list[tuple[ReadTarget, Document | None, Coverage]],
    coverage: tuple[Coverage, ...] = (),
) -> tuple[str, ...]:
    stores = sorted({chosen for t, d, _ in docs if (chosen := _chosen(t, d))})
    picked = f" ({', '.join(stores)}; the store and ZIP are not shown)" if stores else ""
    local = "Pickup and delivery dates are left out, and a stock line's store is withheld"
    found = [f"{local}: each page chose its own store or ZIP from the network location{picked}."]
    through = sorted({SHOPS[c.source].name for c in coverage if c.reason.startswith(READ)})
    if through:
        # The user's browser answers for the account's saved place, which is never shown.
        found.append(
            f"{' and '.join(through)} read through the owner's browser, which answers for the"
            " account's saved place; that place is not shown."
        )
    if destination:
        # Checked 2026-11-26 on the six stores' search pages and their data: no link or
        # parameter sets a store or ZIP; only each page's location form does (section 8).
        found.append(
            f"Stock and pickup for ZIP {destination} are not available: no store's search"
            " page takes a ZIP or a store in its address; each picks one from the network"
            " location, and choosing another needs the page's location form, which hearth"
            " does not fill."
        )
    return tuple(found)


def _store_page(q: ProductQuery, rows: list[Listing]) -> bool:
    """Whether a store's own page already shows the asked product."""
    return any(o.confirmed_on_store_page for o in assemble(q, tuple(rows), (), ()).offers)


def _unique(rows: list[Listing]) -> list[Listing]:
    found: dict[tuple[str, str], Listing] = {}
    for row in rows:
        found.setdefault((row.source, row.item_id or row.url), row)
    return list(found.values())


async def _second_wording(
    q: ProductQuery, read: Read, shops: Mapping[str, Shop], queue: _Queue, first: Searched
) -> tuple[Searched, str | None, int]:
    """One more search per store that read, with the other wording, when no store page has
    the product and the call has room; the queue keeps each store to two reads."""
    second = wordings(q)[1]
    rows, coverage, searched = first
    if second is None:
        return first, None, 0
    if _store_page(q, rows):
        return first, "a store page had it, so no second wording", 0
    if queue.deadline - asyncio.get_running_loop().time() < _SECOND_ROOM_S:
        return first, "no time left for a second wording", 0
    again = {t.source: shops[t.source] for t, doc, _ in searched if doc is not None}
    more, more_coverage, more_searched = await search_stores(
        second, read, again, queue, new_only=q.market == "new"
    )
    relabelled = [c.model_copy(update={"reason": _SECOND + c.reason}) for c in more_coverage]
    joined = (_unique(rows + more), coverage + relabelled, searched + more_searched)
    return joined, None, len(again)


async def _settle(
    q: ProductQuery,
    read: Read,
    shops: Mapping[str, Shop],
    queue: _Queue,
    rows: list[Listing],
    owner: OwnerShops | None = None,
) -> tuple[list[Listing], list[Coverage]]:
    """Product pages for the rows a card leaves undecided, while a slow one can finish."""
    details = _details(q, tuple(rows), shops, owner)
    loop = asyncio.get_running_loop()
    if not details or queue.deadline - loop.time() < _DETAIL_ROOM_S:
        return rows, []
    public = tuple(d for d in details if not d[1].owner)
    settled = await _stage(queue, read, tuple(t for t, _ in public))
    pages = {t.url: (doc, cov) for t, doc, cov in settled}
    refined = {id(row): refine(row, doc) for t, row in public if (doc := pages[t.url][0])}
    coverage = []
    for target, _ in public:
        doc, cov = pages[target.url]
        status = "ok" if doc is not None else cov.status
        reason = "read" if doc is not None else cov.reason.rstrip(".").casefold()
        coverage.append(
            cov.model_copy(update={"status": status, "reason": f"Product page {reason}."})
        )
    if owner is not None and (through := tuple(d for d in details if d[1].owner)):
        more, lines = await owner_pages(owner, shops, queue, through, _READ_CAP)
        refined.update(more)
        coverage.extend(lines)
    return [refined.get(id(row), row) for row in rows], coverage


def _stock_notes(
    q: ProductQuery,
    report: ProductReport,
    searched: list[tuple[ReadTarget, Document | None, Coverage]],
    shops: Mapping[str, Shop],
) -> tuple[str, ...]:
    if any(o.confirmed_on_store_page for o in report.offers):
        return ()
    found: dict[str, set[str]] = {}
    for target, doc, _ in searched:
        if target.source != "bing" and isinstance(doc, ProductPage):
            found.setdefault(target.source, set()).update(stock_reasons(q, doc))
    parts = [
        f"{shops[source].name} ({', '.join(sorted(reasons))})"
        for source, reasons in found.items()
        if reasons
    ]
    no_match = [
        shops[s.source].name
        for s in report.sources
        if s.source in found and not found[s.source] and not s.matched
    ]
    clauses = ["Matching cards: " + ", ".join(parts)] if parts else []
    if no_match:
        clauses.append("No matching priced offer on " + ", ".join(no_match))
    return (" · ".join(clauses) + ".",) if clauses else ()


async def research(
    q: ProductQuery,
    read: Read,
    *,
    shops: Mapping[str, Shop] = SHOPS,
    owner: OwnerShops | None = None,
) -> ProductReport:
    """Each store's search page (through the user's browser for a configured store the
    public reader missed), product pages for undecided rows, then a second wording with its
    own product pages when no store page has the product yet."""
    queue = _Queue(deadline=asyncio.get_running_loop().time() + _CALL_DEADLINE_S)
    first, second = wordings(q)
    rows, coverage, searched = await search_stores(
        first, read, shops, queue, owner, new_only=q.market == "new"
    )
    rows, pages = await _settle(q, read, shops, queue, rows, owner)
    found = (rows, coverage + pages, searched)
    (joined, coverage, searched), skipped, again = await _second_wording(
        q, read, shops, queue, found
    )
    more, pages = await _settle(q, read, shops, queue, joined[len(rows) :])
    every = tuple(coverage + pages)
    report = assemble(q, tuple(rows + more), every, notes(q.destination, searched, every))
    used = (first, second) if again and second else (first,)
    return report.model_copy(
        update={
            "searched": used,
            "notes": (*report.notes, *_stock_notes(q, report, searched, shops)),
            "second_skipped": skipped,
            "second_stores": again,
            "owner_hint": hint(owner, shops, every),
        }
    )


async def search_stores(
    text: str,
    read: Read,
    shops: Mapping[str, Shop],
    queue: _Queue,
    owner: OwnerShops | None = None,
    *,
    new_only: bool = False,
) -> Searched:
    """Each store's search page for the words, read once, with its rows and coverage; a
    configured store the public reader missed is read once through the user's browser."""
    targets = tuple(
        ReadTarget(source=s.key, url=s.search_url(text, new_only=new_only), role="inventory")
        for s in shops.values()
        if s.public
    )
    searched = await _stage(queue, read, targets)
    rows: list[Listing] = []
    coverage: list[Coverage] = []
    for target, doc, read_cov in searched:
        found, cov = _parsed(shops[target.source], doc, read_cov)
        rows.extend(found)
        coverage.append(cov)
    if owner is not None:
        more, coverage = await owner_searches(text, owner, shops, queue, coverage, _READ_CAP)
        rows.extend(more)
    return rows, coverage, searched
