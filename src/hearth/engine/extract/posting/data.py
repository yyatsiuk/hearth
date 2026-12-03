"""The page's own JobPosting data: one posting that is the page's subject, as the data states it.

A page that lists several postings, or whose one posting's title is not the page's own
heading or title, describes no single posting here: a board's list and a search page carry
one JobPosting per card.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from hearth.engine.extract.product.data import Item, elements, micro_item, objects, scalar
from hearth.engine.extract.structured_data import ld_documents, ld_items, schema_types
from hearth.engine.snapshot.dom import text_content
from hearth.engine.snapshot.page import PageSnapshot

_EDITORIAL = frozenset({"Article", "NewsArticle", "BlogPosting", "Report", "TechArticle"})
_UNITS = {"HOUR": "an hour", "DAY": "a day", "WEEK": "a week", "MONTH": "a month", "YEAR": "a year"}
_TYPES = {
    "FULL_TIME": "Full time",
    "PART_TIME": "Part time",
    "CONTRACTOR": "Contractor",
    "TEMPORARY": "Temporary",
    "INTERN": "Internship",
    "PER_DIEM": "Per diem",
    "VOLUNTEER": "Volunteer",
}
_US_DATE = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})$")


@dataclass(frozen=True, slots=True)
class Salary:
    currency: str
    low: float | None
    high: float | None
    unit: str  # "a year", "an hour", or "" when the data names none

    def text(self) -> str:
        amounts = [money(v) for v in (self.low, self.high) if v is not None]
        span = "-".join(dict.fromkeys(amounts))
        return " ".join(filter(None, (self.currency, span, self.unit)))


@dataclass(frozen=True, slots=True)
class PostingData:
    title: str
    employer: str
    places: tuple[str, ...]
    remote: bool
    employment: tuple[str, ...]
    salary: Salary | None
    estimate: Salary | None
    posted: date | None
    valid_through: date | None


def money(value: float) -> str:
    return f"{value:,.0f}" if float(value).is_integer() else f"{value:,.2f}"


def stated_date(value: object) -> date | None:
    """ISO ("2026-11-21", "2026-10-02T05:00:00.000Z") or US ("11/24/2026") dates."""
    text = scalar(value)
    if match := _US_DATE.match(text):
        month, day, year = (int(g) for g in match.groups())
        try:
            return date(year, month, day)
        except ValueError:
            return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except ValueError:
        return None


def _number(value: object) -> float | None:
    text = scalar(value).replace(",", "")
    try:
        number = float(text)
    except ValueError:
        return None
    return number if number > 0 else None


def _salary(value: object) -> Salary | None:
    if not isinstance(value, Mapping):
        return None
    amount = value.get("value")
    stated = amount if isinstance(amount, Mapping) else {"value": amount}
    low = _number(stated.get("minValue")) or _number(stated.get("value"))
    high = _number(stated.get("maxValue"))
    if low is None and high is None:
        return None
    unit = _UNITS.get(scalar(stated.get("unitText") or value.get("unitText")).upper(), "")
    return Salary(scalar(value.get("currency")), low, high, unit)


def _name(value: object) -> str:
    named = next(iter(objects(value)), None)
    return scalar(named.get("name")) if named is not None else scalar(value)


def _place(value: Mapping[str, Any]) -> str:
    address = value.get("address", value)
    if isinstance(address, str):
        return " ".join(address.split())
    if not isinstance(address, Mapping):
        return ""
    country = address.get("addressCountry")
    parts = (
        scalar(address.get("addressLocality")),
        scalar(address.get("addressRegion")),
        scalar(country.get("name") if isinstance(country, Mapping) else country),
    )
    return ", ".join(p for p in parts if p)


def _parse(item: Item) -> PostingData:
    places = tuple(dict.fromkeys(p for v in objects(item.get("jobLocation")) if (p := _place(v))))
    kinds = item.get("employmentType")
    listed = kinds if isinstance(kinds, list) else [kinds]
    return PostingData(
        title=scalar(item.get("title")),
        employer=_name(item.get("hiringOrganization")),
        places=places,
        remote="TELECOMMUTE" in scalar(item.get("jobLocationType")).upper(),
        employment=tuple(t for k in listed if (t := _TYPES.get(scalar(k).upper(), ""))),
        salary=_salary(item.get("baseSalary")),
        estimate=_salary(item.get("estimatedSalary")),
        posted=stated_date(item.get("datePosted")),
        valid_through=stated_date(item.get("validThrough")),
    )


def _key(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.casefold()))


def _headings(snapshot: PageSnapshot) -> set[str]:
    named = {_key(text_content(n)) for n in elements(snapshot.root) if n.tag == "h1"}
    return {k for k in (*named, _key(snapshot.title)) if k}


def posting_data(snapshot: PageSnapshot) -> PostingData | None:
    """The one JobPosting that is the page's subject, or None."""
    nodes = tuple(elements(snapshot.root))
    scripts = [
        text_content(n)
        for n in nodes
        if n.tag == "script" and "ld+json" in n.attrs.get("type", "").lower()
    ]
    items = [i for doc in ld_documents(scripts) for i in ld_items(doc)]
    types = {t for i in items for t in schema_types(i.get("@type"))}
    postings = [i for i in items if "JobPosting" in schema_types(i.get("@type"))]
    postings += [
        micro_item(n)
        for n in nodes
        if "itemscope" in n.attrs
        and not n.attrs.get("itemprop")
        and "JobPosting" in schema_types(n.attrs.get("itemtype", "").split())
    ]
    if types & _EDITORIAL or not postings:
        return None
    titled = {_key(scalar(p.get("title"))): p for p in postings if scalar(p.get("title"))}
    headings = _headings(snapshot)
    named = [
        p for k, p in titled.items() if any(k in h or (len(h) >= 12 and h in k) for h in headings)
    ]
    if len(titled) == 1 and len(postings) <= 2 and named:
        return _parse(named[0])  # a page can repeat its posting in JSON-LD and microdata
    return None
