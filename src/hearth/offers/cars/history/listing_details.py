"""VIN-local listing badges and dealer language without seller contact data."""

import re
from hashlib import blake2s
from urllib.parse import urljoin, urlsplit

from hearth.offers.cars.marketplaces.cards import Line
from hearth.offers.cars.privacy import has_contact, mentions_private_name, private_names

_DESCRIPTION = re.compile(
    r"(?:dealer(?:'s)? (?:description|comments|notes)|seller(?:'s)? (?:description|notes)|"
    r"about this vehicle|vehicle description|more from the seller)",
    re.I,
)
_TERM = re.compile(r"\bas[- ]is\b|\brebuilt\b|\bsalvage\b|\bframe\b|\bflood(?:ed)?\b", re.I)
_NEGATED = re.compile(r"\b(?:no|not|never|without|free of)\b[^.!?;]{0,24}$", re.I)
_DEALER = re.compile(r"^(?:dealer(?:ship)?(?: name)?|selling dealer)\s*:\s*(.{2,80})$", re.I)
_HISTORY = re.compile(r"(?:vehicle (?:history|history report)|history report)", re.I)
_COMPANIES = {"carfax": "CARFAX", "autocheck": "AutoCheck", "experian": "AutoCheck"}
_DETAIL = re.compile(
    r"/(?:cars-for-sale/(?:vehicle|vehicledetails|listing)|used-cars-for-sale/listing|"
    r"vehicledetail|inventory/(?:used|new)[^/]*|vehicles?)/(?:[^/?#]+)",
    re.I,
)


def description_terms(region: tuple[Line, ...]) -> tuple[str, ...]:
    phrases: dict[str, None] = {}
    level = 0
    in_description = False
    for line in region:
        name, sep, description = line.text.partition(":")
        if _DESCRIPTION.fullmatch(name):
            in_description = True
            level = line.heading
            text = description if sep else ""
        elif line.heading and (not level or line.heading <= level):
            in_description = False
            continue
        elif in_description:
            text = line.text
        else:
            continue
        for term in _TERM.finditer(text):
            if _NEGATED.search(text[max(0, term.start() - 32) : term.start()]):
                continue
            word = term[0].lower()
            phrases["as-is" if word.startswith("as") else word] = None
    return tuple(phrases)


def history_companies(region: tuple[Line, ...]) -> tuple[str, ...]:
    # A company name in general dealership boilerplate is not a history attribution.
    companies: dict[str, None] = {}
    in_history = False
    for line in region:
        if line.heading:
            in_history = bool(_HISTORY.fullmatch(line.text.rstrip(":")))
        if in_history or re.search(
            r"\b(?:report|history|owner|accident|damage)\b", line.text, re.I
        ):
            for key, label in _COMPANIES.items():
                if re.search(rf"\b{key}\b", line.text, re.I) or any(
                    _company_host(link, key) for link in line.links
                ):
                    companies[label] = None
    return tuple(companies)


def _company_host(link: str, company: str) -> bool:
    try:
        host = urlsplit(link).hostname or ""
    except ValueError:
        return False
    domain = f"{company}.com"
    return host == domain or host.endswith("." + domain)


def dealer_id(region: tuple[Line, ...]) -> str | None:
    names = private_names(line.text for line in region)
    keys = {
        re.sub(r"[^a-z0-9]", "", m[1].lower())
        for line in region
        if (m := _DEALER.fullmatch(line.text))
        and not has_contact(m[1])
        and not mentions_private_name(m[1], names)
    }
    keys.difference_update(
        {"", "dealer", "dealership", "unknown", "private", "privateseller", "na"}
    )
    return blake2s(keys.pop().encode(), digest_size=12).hexdigest() if len(keys) == 1 else None


def listing_detail(region: tuple[Line, ...], url: str) -> str | None:
    if not region or not region[0].heading or len(region[0].links) != 1:
        return None
    try:
        detail = urljoin(url, region[0].links[0])
        if detail != url and _DETAIL.search(urlsplit(detail).path):
            return detail
    except ValueError:
        return None
    return None
