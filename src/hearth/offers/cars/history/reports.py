"""Display only the published fields of a vehicle history report or recall lookup."""

import re
from urllib.parse import urlsplit

from hearth.models import Document, Frozen
from hearth.offers.cars.history.observations import (
    badges,
    count,
    fields,
    matches,
    mentioned_vins,
    only,
    visible_lines,
)
from hearth.offers.cars.source_reads import wall_status

_ODOMETER = re.compile(
    r"last (?:reported )?odometer(?: reading)?\s*:?\s*([\d,]{1,12})\s*(?:mi(?:les?)?)?", re.I
)
_TEASER = re.compile(r"\bwe found ([\d,]{1,8}) historical records for this vehicle\b", re.I)
_PURCHASE = re.compile(r"\b(?:purchase|buy|select (?:a|your) (?:report|package))\b", re.I)


class FreeReport(Frozen):
    url: str
    listing: str
    summary: tuple[str, ...] = ()
    status: str
    historical_records: int | None = None


def free_report(doc: Document, url: str, listing: str, vin: str) -> FreeReport:
    status = wall_status(doc) or doc.status
    data = visible_lines(doc.markdown)
    visible = " ".join(line.text for line in data)
    vins = mentioned_vins(visible)
    same_publisher = (urlsplit(doc.final_url).hostname or "").removeprefix("www.") == (
        urlsplit(url).hostname or ""
    ).removeprefix("www.")
    # A VIN-verified listing supplied the direct sponsored link. The purchase page
    # can omit the VIN, but a visible conflicting VIN or a different host breaks that binding.
    teaser = _TEASER.search(visible)
    opening = visible[:800]
    has_price = bool(re.search(r"\$\d+(?:\.\d\d)?", opening))
    purchase = (
        status == "ok"
        and same_publisher
        and (
            (has_price and bool(_PURCHASE.search(opening) or teaser))
            or (teaser is not None and bool(_PURCHASE.search(opening)))
        )
    )
    if status == "paywall" or purchase:
        number = teaser[1].replace(",", "") if teaser and same_publisher and vins <= {vin} else ""
        return FreeReport(
            url=url,
            listing=listing,
            status="paywall",
            historical_records=int(number) if number.isdigit() else None,
        )
    if status != "ok":
        code = f" (HTTP {doc.http_status})" if doc.http_status is not None else ""
        return FreeReport(url=url, listing=listing, status=status + code)
    if vins != {vin}:
        return FreeReport(url=url, listing=listing, status="report VIN unverified")
    text = fields(data)
    reported = badges(text)
    last = only({count(m[1]) for m in matches(_ODOMETER, text) if m[1].replace(",", "").isdigit()})
    owners, accident, title, records = (
        reported["owners"],
        reported["accident"],
        reported["title"],
        reported["service_records"],
    )
    summary = tuple(
        filter(
            None,
            (
                f"{owners} owners" if owners is not None else "",
                str(accident) if accident is not None else "",
                f"{title} title" if title is not None else "",
                f"{records} service records" if records is not None else "",
                f"last reported {last:,} mi" if last is not None else "",
            ),
        )
    )
    return FreeReport(
        url=url,
        listing=listing,
        summary=summary,
        status="ok" if summary else "no report fields shown",
    )
