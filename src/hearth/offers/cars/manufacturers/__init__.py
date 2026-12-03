"""Public manufacturer model pages and dated, scoped offer terms."""

from hearth.offers.cars.contracts import Batch, CarQuery, Provider, Ref
from hearth.offers.cars.guides._evidence import batch
from hearth.offers.cars.guides._provider import AutoURL, ValueProvider
from hearth.offers.cars.manufacturers.honda import honda
from hearth.offers.cars.manufacturers.offers import subaru, tesla

_CIVIC = "https://automobiles.honda.com/civic-sedan"


def _civic(q: CarQuery) -> str | None:
    if (
        q.effective_topic == "msrp"
        and (q.make or "").casefold() == "honda"
        and (q.model or "").casefold() == "civic sedan"
    ):
        return _CIVIC
    return None


def _offers(make: str, url: str) -> AutoURL:
    def target(q: CarQuery) -> str | None:
        return (
            url if q.effective_topic == "incentives" and (q.make or "").casefold() == make else None
        )

    return target


def _honda(q: CarQuery, ref: Ref, markdown: str) -> Batch:
    if ref.url.rstrip("/") == _CIVIC:
        return honda(q, ref, markdown)
    return batch(
        ref, status="partial", reason="No supported trim-specific terms on the Honda offers page."
    )


def _directory(q: CarQuery, ref: Ref, markdown: str) -> Batch:
    if ref.source == "ford":
        reason = (
            "Ford pricing and dealer referral page. No verified model-specific incentive terms."
        )
    else:
        reason = "Toyota offer directory. No verified model-specific incentive terms."
    return batch(ref, status="partial", reason=reason)


PROVIDERS: tuple[Provider, ...] = (
    ValueProvider(
        "honda",
        "automobiles.honda.com",
        r"/(?:civic-sedan|tools/current-offers)/?",
        "guide",
        _honda,
        _civic,
    ),
    ValueProvider(
        "tesla",
        "www.tesla.com",
        r"/current-offers/?",
        "terms",
        tesla,
        _offers("tesla", "https://www.tesla.com/current-offers"),
    ),
    ValueProvider(
        "subaru",
        "www.subaru.com",
        r"/special-offers\.html",
        "terms",
        subaru,
        _offers("subaru", "https://www.subaru.com/special-offers.html"),
    ),
    ValueProvider(
        "toyota", "www.toyota.com", r"/deals-incentives/(?:washington/)?", "terms", _directory
    ),
    ValueProvider(
        "ford",
        "www.ford.com",
        r"/trucks/f150/(?:pricing-and-incentives|incentives-and-offers)/",
        "terms",
        _directory,
    ),
)
