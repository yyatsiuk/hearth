"""Public model guide providers in registry order."""

from hearth.offers.cars.contracts import Batch, CarQuery, Provider, Ref
from hearth.offers.cars.guides._evidence import batch
from hearth.offers.cars.guides._provider import MODEL, ValueProvider, caredge_url, kbb_url
from hearth.offers.cars.guides.caredge import caredge
from hearth.offers.cars.guides.kbb import kbb


def _edmunds(q: CarQuery, ref: Ref, markdown: str) -> Batch:
    # A successful read has no verified appraisal parser. A fresh refusal is handled upstream.
    return batch(
        ref, status="unsupported", reason="No supported public Edmunds appraisal on this read."
    )


PROVIDERS: tuple[Provider, ...] = (
    ValueProvider("kbb", "www.kbb.com", rf"{MODEL}/(?:19|20)\d{{2}}/", "guide", kbb, kbb_url),
    ValueProvider(
        "caredge",
        "caredge.com",
        rf"{MODEL}/(?:depreciation|costs)/?",
        "guide",
        caredge,
        caredge_url,
    ),
    ValueProvider(
        "edmunds",
        "www.edmunds.com",
        rf"{MODEL}/(?:19|20)\d{{2}}/appraisal-value/",
        "guide",
        _edmunds,
    ),
)
