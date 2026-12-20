"""Dated, scoped evidence used by guide and manufacturer readers."""

import re
from decimal import Decimal
from typing import Literal
from urllib.parse import urlsplit

from hearth.offers.cars.contracts import Batch, Claim, Coverage, Ref, Row

type Unit = Literal["USD", "mi", "percent", "months", "days", "count"]
type Status = Literal[
    "ok", "partial", "empty", "refused", "paywall", "not_found", "error", "unsupported", "skipped"
]


def at(ref: Ref, locator: str) -> Ref:
    return ref.model_copy(update={"locator": locator})


def claim(
    ref: Ref,
    field: str,
    value: str | Decimal | int,
    unit: Unit | None = None,
    qualifier: str | None = None,
) -> Claim:
    return Claim(field=field, value=value, unit=unit, qualifier=qualifier, refs=(ref,))


def batch(
    ref: Ref,
    rows: tuple[Row, ...] = (),
    *,
    status: Status = "ok",
    reason: str = "",
    action: str | None = None,
) -> Batch:
    if action is None and status in {"refused", "paywall"}:
        action = "Open this public page in your browser."
    return Batch(
        rows=rows,
        coverage=(
            Coverage(
                source=ref.source,
                url=ref.url,
                read_at=ref.read_at,
                status=status,
                reason=reason,
                human_action=action,
            ),
        ),
    )


def slug(value: str) -> str:
    return "-".join(value.casefold().split())


# The first path segment on these guides is a make, never a tool, profile or account.
MAKES = (
    "acura|alfa-romeo|aston-martin|audi|bentley|bmw|buick|cadillac|chevrolet|chrysler|"
    "dodge|ferrari|fiat|fisker|ford|genesis|gmc|honda|hummer|hyundai|ineos|infiniti|"
    "isuzu|jaguar|jeep|karma|kia|lamborghini|land-rover|lexus|lincoln|lotus|lucid|"
    "maserati|mazda|mclaren|mercedes-benz|mercury|mini|mitsubishi|nissan|oldsmobile|"
    "plymouth|polestar|pontiac|porsche|ram|rivian|rolls-royce|saab|saturn|scion|smart|"
    "subaru|suzuki|tesla|toyota|vinfast|volkswagen|volvo"
)

_MAKE = re.compile(rf"\b(?:{MAKES.replace('-', '[ -]')})\b", re.I)
_GUIDE_SUFFIX = re.compile(
    r"^(?:\s*[-|:,.\u2013\u2014(&]|\s+(?:price|prices|pricing|value|values|depreciation|"
    r"costs?|ownership|review|reviews|specs?|reliability|fair purchase|annual depreciation|"
    r"insurance|maintenance)\b)",
    re.I,
)


def _named_subject(ref: Ref, heading: str) -> re.Match[str] | None:
    if re.search(r"\b(?:vs\.?|versus|compar(?:e|ing|ison))\b", heading, re.I):
        return None
    make_slug, model_slug, page = urlsplit(ref.url).path.strip("/").split("/")
    model = r"[\s-]+".join(map(re.escape, model_slug.split("-")))
    make = r"[\s-]+".join(map(re.escape, make_slug.split("-")))
    found = re.search(
        rf"\b(?:(?P<year>(?:19|20)\d{{2}})\s+)?"
        rf"(?P<make>{make})\s+(?P<model>{model})\b",
        heading,
        re.I,
    )
    if not found or (page.isdecimal() and found["year"] and found["year"] != page):
        return None
    tail = heading[found.end() :].strip(" *")
    if re.match(r"^[\s:,(|\-\u2013\u2014]*(?:hybrid|PHEV|AWD|4WD|FWD|RWD|electric)\b", tail, re.I):
        return None
    if tail and not _GUIDE_SUFFIX.match(" " + tail):
        return None
    return found


def other_vehicle(ref: Ref, heading: str) -> bool:
    return bool(_MAKE.search(heading) and not _named_subject(ref, heading))


def model_claims(ref: Ref, markdown: str) -> tuple[Claim, ...]:
    """Require agreement between any vehicle named in the page title and main headings."""
    page = urlsplit(ref.url).path.rstrip("/").rsplit("/", 1)[-1]
    headings = [line[2:].strip(" *") for line in markdown.splitlines() if line.startswith("# ")]
    if any(other_vehicle(ref, heading) for heading in headings):
        return ()
    matches = [found for h in headings if (found := _named_subject(ref, h))]
    years = {m["year"] for m in matches if m["year"]}
    if len(years) > 1:
        return ()
    for found in matches:
        if not page.isdecimal() or found["year"] == page:
            evidence = at(ref, "model guide heading")
            claims = [claim(evidence, key, found[key]) for key in ("make", "model")]
            if years:
                claims.append(claim(evidence, "year", int(next(iter(years)))))
            return tuple(claims)
    return ()
