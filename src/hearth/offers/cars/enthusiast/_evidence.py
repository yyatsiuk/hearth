"""Auction claim types and bounded parsers for public vehicle fields."""

import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from hearth.offers.availability.places import _STATES as _US_REGIONS
from hearth.offers.cars.contracts import Claim, Ref, Row
from hearth.offers.cars.privacy import mentions_private_name, private_names
from hearth.offers.cars.vin import join_vin, normalize_vin

from ._markdown import Label, Section

_PROVINCES = frozenset(
    ["AB", "BC", "MB", "NB", "NL", "NS", "NT", "NU", "ON", "PE", "QC", "SK", "YT"]
)
_CITY = r"[A-Za-z][A-Za-z .'-]{0,37}"
_MONEY = (
    r"(?:(?:USD\s*\$|US\s*\$|\$|USD\s+)\s*)?(\d{1,3}(?:,\d{3})+|\d{1,12})"
    r"(\.\d{2})?(?:\s*(?:USD|US\$))?"
)
_DATE = (
    r"(?P<date>\d{4}[-/]\d{2}[-/]\d{2}|\d{1,2}/\d{1,2}/\d{2,4}|"
    r"[A-Za-z]{3,9}\.?\s+\d{1,2},?\s+\d{4})"
)
_TIME = (
    r"(?P<time>(?:\d{1,2}:\d{2}(?:\s*[AP]M)?|\d{1,2}\s+[AP]M)"
    r"(?:\s+(?:[PMCE][DS]T|[PMCE]T|UTC|GMT))?)"
)
_WEEKDAY = (
    r"Mon(?:day)?|Tue(?:sday)?|Wed(?:nesday)?|Thu(?:rsday)?|"
    r"Fri(?:day)?|Sat(?:urday)?|Sun(?:day)?"
)
_EVENT = re.compile(
    rf"^(?:on )?(?:(?:{_WEEKDAY})\.?,?\s+)?{_DATE}"
    rf"(?:,?\s+(?:at\s+)?{_TIME})?(?:,\s+(?:{_WEEKDAY}))?$",
    re.I,
)
_MILES = re.compile(
    r"^(\d{1,3}(?:,\d{3})+|\d{1,7})(?:\s*(mi\.?|miles|km))?"
    r"(?:\s*\(?\s*(Actual|Not Actual|Not Actual Mileage|Indicated|Exempt|"
    r"Exceeds Mechanical Limits|Inoperable|Not Required|TMU|Shown)\s*\)?)?$",
    re.I,
)
_DAMAGE = re.compile(
    r"(?:front end|rear end|left rear|right rear|left front|right front|left side|right side|"
    r"front|rear|side|all over|minor dent[s]?[/ ](?:and )?scratches|minor dents?|"
    r"mechanical|normal wear|undercarriage|roof|water/flood|flood|water|hail|"
    r"burn(?: - (?:interior|engine))?|biohazard/chemical|vandalism|rollover|theft|"
    r"stripped|collision|unknown|none)",
    re.I,
)
_TITLE = re.compile(
    r"(?:[A-Z]{2}\s*-\s*)?(?:Clean(?: Title)?|Rebuilt(?: Title)?|Salvage(?: Title| Certificate)?|"
    r"(?:[A-Z]{2}\s+)?CERTIFICATE OF (?:TITLE|SALVAGE)(?:\s*[-\u2013]\s*(?:SALVAGE|REBUILT))?|"
    r"(?:SALVAGE|NON-REPAIRABLE|NON REPAIRABLE|JUNK|FLOOD)\s+(?:TITLE|CERTIFICATE)|"
    r"Dis/dlr/exp Only Clean Title - Clean Title|"
    r"BILL OF SALE|PARTS ONLY|Non-Repairable|Junk|Flood|Clear|"
    r"(?:Title|Sale) Pending)(?:\s*\([A-Z]{2}\))?",
    re.I,
)
_MAKES = (
    "Mercedes-Benz",
    "Mercedes-AMG",
    "Land Rover",
    "Aston Martin",
    "Alfa Romeo",
    "Rolls-Royce",
    "AM General",
    "De Tomaso",
    "International Harvester",
)
_MODELS = re.compile(
    r"^(Land Cruiser|Range Rover(?: Sport)?|Grand Cherokee|Model [S3XY]|"
    r"CX-\d+|MX-5 Miata|Crown Victoria|Civic Type R|El Camino|Silverado \d{4}|"
    r"FJ Cruiser|Ford GT|GR Corolla|Bronco Sport|Mach-E)(?:\s|$)",
    re.I,
)
_TRIM = re.compile(
    r"^(LE|SE|XSE|XLE|LX|EX-L|EX|Limited|Touring|Sport|Premium|Platinum|"
    r"Long Range(?: Performance)?|Performance|FJ[4568]\d|TRD(?: Pro| Off-Road)?)\b",
    re.I,
)


def usd(raw: str, *, allow_bare: bool = False) -> Decimal | None:
    if not allow_bare and not ("$" in raw or "USD" in raw.upper()):
        return None
    match = re.fullmatch(_MONEY, raw.strip(), re.I)
    if match is None:
        return None
    return Decimal(match[1].replace(",", "") + (match[2] or ""))


def event(raw: str) -> tuple[date, str | None] | None:
    match = _EVENT.fullmatch(raw)
    if match is None:
        return None
    token = match["date"].replace(",", "").replace(".", "")
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y", "%m/%d/%y", "%b %d %Y", "%B %d %Y"):
        try:
            day = datetime.strptime(token, fmt).date()
        except ValueError:
            continue
        return day, match["time"]
    return None


def location(raw: str) -> tuple[str, str] | None:
    """Require an explicit city/state or city/province; the host is no geographic proof."""
    parts = re.fullmatch(
        rf"(?P<city>{_CITY})(?:,\s*|\s+\()(?P<region>[A-Z][A-Za-z ]{{1,20}}?)\)?"
        r"(?:\s+\d{5}(?:-\d{4})?)?(?:\s*,?\s*(?P<country>USA|US|United States|Canada))?",
        raw,
        re.I,
    )
    if parts:
        city, region, stated = parts["city"], parts["region"].strip().upper(), parts["country"]
    elif yard := re.fullmatch(rf"([A-Z]{{2}})\s*-\s*({_CITY})", raw, re.I):
        city, region, stated = yard[2], yard[1].upper(), None
    else:
        return None
    if stated and stated.casefold() == "canada":
        return (f"{city}, {region}", "CA") if region in _PROVINCES else None
    if state := _US_REGIONS.get(region.casefold()):
        return f"{city.title() if city.isupper() else city}, {state.upper()}", "US"
    if region in _PROVINCES and not stated:
        return f"{city.title() if city.isupper() else city}, {region}", "CA"
    return None


def _identity(text: str) -> tuple[int, str, str, str | None] | None:
    match = re.match(r"^(?:[\d,.]+k?[- ](?:mile|mi)\s+)?((?:18|19|20)\d{2})\s+(.+)$", text, re.I)
    if match is None:
        return None
    rest = match[2]
    make = next((item for item in _MAKES if rest.casefold().startswith(item.casefold() + " ")), "")
    if not make:
        make = rest.split()[0]
    model_text = rest[len(make) :].lstrip()
    if not model_text or not re.fullmatch(r"[A-Za-z0-9 &-]{1,24}", make):
        return None
    model = multi[1] if (multi := _MODELS.match(model_text)) else model_text.split()[0]
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 .+/-]{0,33}", model):
        return None
    trim_text = model_text[len(model) :].lstrip()
    trim = _TRIM.match(trim_text)
    return int(match[1]), make, model, trim[1] if trim else None


def heading_matches_path(title: str, path: str, *, year: bool = True) -> bool:
    if (identity := _identity(title)) is None:
        return False
    model_year, make, model, _ = identity
    parts = (str(model_year), make, model) if year else (make, model)
    token = re.sub(r"[^a-z0-9]+", "-", " ".join(parts).casefold())
    scope = re.sub(r"[^a-z0-9]+", "-", path.casefold())
    return f"-{token}-" in f"-{scope}-"


@dataclass(frozen=True)
class Evidence:
    ref: Ref
    section: Section
    excluded_names: frozenset[str] = frozenset()

    def person_names(self) -> frozenset[str]:
        table = (
            f"{name}: {value}"
            for name, value in zip(self.section.columns, self.section.values, strict=True)
        )
        return self.excluded_names | private_names(
            (*(line for _, line in self.section.visible()), *table)
        )

    def claim(
        self,
        field: str,
        value: str | int | Decimal | bool,
        evidence: Label,
        *,
        unit: Literal["USD", "mi"] | None = None,
        qualifier: str | None = None,
    ) -> Claim:
        ref = self.ref.model_copy(
            update={
                "locator": f"{self.ref.locator} · {evidence.name} (line {evidence.line})",
            }
        )
        return Claim(field=field, value=value, unit=unit, refs=(ref,), qualifier=qualifier)

    def first(self, *names: str) -> Label | None:
        for name in names:
            item = self.section.one(name)
            if item is not None and item.value:
                return item
        return None

    def allows_usd(self) -> bool:
        currencies = self.section.labels("Currency", "Bid Currency", "Price Currency")
        return all(
            item.value.casefold() in {"usd", "us dollar", "us dollars"} for item in currencies
        )

    def usd(self, raw: str) -> Decimal | None:
        return usd(raw) if self.allows_usd() else None

    def price(self, field: str, *names: str) -> tuple[Claim, ...]:
        observed = self.first(*names)
        if observed is None or (amount := self.usd(observed.value)) is None:
            return ()
        return (self.claim(field, amount, observed, unit="USD", qualifier=observed.name),)

    def dates(self, *names: str) -> tuple[Claim, ...]:
        label = self.first(*names)
        if label is None or (observed := event(label.value)) is None:
            return ()
        day, time = observed
        at = self.claim("event_date", day.isoformat(), label, qualifier=label.name)
        return (at, self.claim("event_time", time, label, qualifier=label.name)) if time else (at,)

    def geography(self, *names: str) -> tuple[Claim, ...]:
        label = self.first(*names)
        country = self.first("Country", "Vehicle Country", "Auction Country")
        excluded = self.person_names()
        geo = (
            location(label.value)
            if label and not mentions_private_name(label.value, excluded)
            else None
        )
        explicit = (
            {
                "us": "US",
                "usa": "US",
                "united states": "US",
                "ca": "CA",
                "canada": "CA",
            }.get(country.value.casefold(), "other")
            if country
            else None
        )
        if country and explicit:
            code = self.claim("country", explicit, country)
            return (
                (self.claim("location", geo[0], label), code)
                if geo and label and geo[1] == explicit
                else (code,)
            )
        if geo and label:
            return (self.claim("location", geo[0], label), self.claim("country", geo[1], label))
        return ()

    def common(self, *, indicated: bool = False) -> tuple[Claim, ...]:
        return (
            *self.identity(),
            *self.vin(),
            *self.odometer(indicated=indicated),
            *self.category(
                "title_label",
                _TITLE,
                "Title Status",
                "Title Brand",
                "Title Code",
                "Sale Document",
                "Title Type",
                "Title State/Type",
                "Title",
            ),
            *self.category("damage", _DAMAGE, "Primary Damage", "Damage"),
            *self.category("primary_damage", _DAMAGE, "Primary Damage"),
            *self.category("secondary_damage", _DAMAGE, "Secondary Damage"),
            *self.geography(
                "Vehicle Location",
                "Sale Location",
                "Yard",
                "Auction Branch",
                "Branch",
                "Location",
                "Auction Location",
            ),
        )

    def identity(self) -> tuple[Claim, ...]:
        parsed = _identity(self.section.title)
        if parsed is None:
            return ()
        year, make, model, trim = parsed
        if make.casefold() == "mazda" and model.casefold() in {"mx-5", "mx-5 miata"}:
            model = "Miata"
        title = Label("vehicle heading", "", self.section.start)
        claims = (
            self.claim("year", year, title),
            self.claim("make", make, title),
            self.claim("model", model, title),
        )
        stated = self.first("Trim")
        if (
            stated
            and _TRIM.fullmatch(stated.value)
            and (trim is None or trim.casefold() == stated.value.casefold())
        ):
            return (*claims, self.claim("trim", stated.value, stated))
        return (*claims, self.claim("trim", trim, title)) if trim and stated is None else claims

    def vin(self) -> tuple[Claim, ...]:
        label = self.first("VIN", "VIN (Status)", "Chassis Number", "Chassis", "Chassis/VIN")
        if label is None:
            return ()
        raw = label.value.upper()
        if full := normalize_vin(raw):
            claims = [self.claim("vin", full, label), self.claim("vin_completeness", "full", label)]
            if join_vin(full) is None:
                claims.append(self.claim("vin_checksum", "unverified", label))
            return tuple(claims)
        if re.fullmatch(r"[A-HJ-NPR-Z0-9*•\u00d7-]{8,24}", raw) and (
            "*" in raw or "•" in raw or "\u00d7" in raw or raw.endswith("XXX")
        ):
            return (self.claim("vin_completeness", "masked", label),)
        if label.name.lower().startswith("chassis") and re.fullmatch(r"[A-Z0-9-]{5,16}", raw):
            return (self.claim("chassis_id", raw, label),)
        return ()

    def odometer(self, *, indicated: bool) -> tuple[Claim, ...]:
        label = self.first("Odometer", "Mileage", "Indicated Mileage", "Odometer (mi)")
        if label is None or (reading := _MILES.fullmatch(label.value)) is None:
            return ()
        digits, unit, qualification = reading.groups()
        if unit and unit.lower() == "km":
            return ()
        qualifier = qualification or ""
        if not qualifier:
            stated = self.first("Odometer Status", "Odometer Qualifier")
            if stated and (matched := _MILES.fullmatch(f"0 {stated.value}")):
                qualifier = matched[3] or ""
        amount = int(digits.replace(",", ""))
        if not qualifier and indicated:
            qualifier = "Indicated"
        claims = [self.claim("miles", amount, label, unit="mi", qualifier=qualifier or None)]
        if qualifier:
            claims.append(self.claim("odometer_qualifier", qualifier, label))
        if qualifier.casefold() in {"indicated", "shown"}:
            claims.append(
                self.claim("indicated_miles", amount, label, unit="mi", qualifier=qualifier)
            )
        return tuple(claims)

    def category(self, field: str, allowed: re.Pattern[str], *names: str) -> tuple[Claim, ...]:
        label = self.first(*names)
        return (
            (self.claim(field, label.value, label),)
            if label and allowed.fullmatch(label.value)
            else ()
        )


def make_row(e: Evidence, key: str, claims: tuple[Claim, ...], *, archived: bool = False) -> Row:
    if e.section.link:
        link = Label("public vehicle link", "", e.section.start)
        claims += (e.claim("listing_url", e.section.link, link),)
    return Row(key=key, kind="record" if archived else "lot", refs=(e.ref,), claims=claims)
