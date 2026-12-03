"""Conservative, VIN-local projection of public listing and auction text."""

import re
from datetime import date, datetime
from decimal import Decimal
from itertools import pairwise
from typing import Literal
from urllib.parse import unquote, urljoin, urlsplit
from zoneinfo import ZoneInfo

from hearth.models import Document, Frozen
from hearth.offers.cars.analysis.evidence import mileage_interval, uncertain_odometer
from hearth.offers.cars.contracts import CarQuery, Ref, Row, _public_url
from hearth.offers.cars.enthusiast._markdown import cells, clean
from hearth.offers.cars.history.listing_details import (
    dealer_id,
    description_terms,
    history_companies,
)
from hearth.offers.cars.marketplaces.cards import (
    INACTIVE,
    Line,
    autotrader_detail,
    cards,
    identity,
    lines,
    pieces,
)
from hearth.offers.cars.marketplaces.facts import _LOCATION
from hearth.offers.cars.privacy import has_contact, mentions_private_name, private_names
from hearth.offers.cars.vin import normalize_vin

_PACIFIC = ZoneInfo("America/Los_Angeles")
_VIN = re.compile(r"(?<![A-Z0-9])[A-HJ-NPR-Z0-9]{17}(?![A-Z0-9])", re.I | re.ASCII)
_BOUNDARY = re.compile(
    r"^(?:similar|recommended|related|more|recent|other) "
    r"(?:vehicles|cars|listings|lots|auctions)\b|"
    r"^(?:you (?:may|might) also like|people also viewed|current (?:BaT )?auctions|"
    r"comments|bidding|bid history|contact (?:us|the seller)|disclaimer)\b",
    re.I,
)
_SUBJECT_VIN = re.compile(
    r"^(?:VIN(?: Number)?|chassis(?: number)?|serial number)\s*[:#]?\s*", re.I
)
_LABEL = re.compile(
    r"^(?:VIN(?: Number)?|chassis(?: number)?|serial number|odometer(?: reading)?|mileage|"
    r"location|vehicle location|seller type|title(?: brand| type| status)?|primary damage|"
    r"asking price|listed price|dealer price|auction date|listing date|sold for|"
    r"last reported odometer(?: reading)?|number of (?:previous )?owners|owners|"
    r"accident/damage|service records|vehicle use|photos)\s*:?$",
    re.I,
)
_NON_PAGE = re.compile(
    r"(?:^|/)(?:checkout|login|log-in|signin|sign-in|register|subscribe|paywall|"
    r"vin-decoder|vin-lookup|profile|members|users|account|print)(?:/|$)",
    re.I,
)
_NUMBER = r"(?:\d{1,3}(?:,\d{3}){1,2}|\d{1,9})"
_DATE = (
    r"\d{4}-\d\d-\d\d|\d{1,2}/\d{1,2}/\d{4}|"
    r"[A-Za-z]{3,9} \d{1,2},? \d{4}"
)
_LABEL_DATE = re.compile(
    rf"(?P<label>auction date|sale date|date sold|sold(?: on)?|auction ended(?: on)?|"
    rf"listing date|date listed|listed(?: on)?|posted(?: on)?|page date|published(?: on)?)"
    rf"\s*[:·]?\s+(?P<day>{_DATE})[.!]?",
    re.I,
)
_MILES = re.compile(
    rf"(?:(?:mileage|odometer)(?: reading)?\s*[:·]?\s*)?({_NUMBER})\s*(mi(?:les?)?)"
    r"(?:\s*\((?:actual|indicated)\))?\.?",
    re.I,
)
_LABEL_MILES = re.compile(rf"(?:mileage|odometer)\s*:\s*({_NUMBER})(?:\s+\(actual\))?", re.I)
_KM = re.compile(rf"(?:mileage|odometer)\s*[:·]?\s*({_NUMBER})\s*(?:km|kilometers?)", re.I)
_AMOUNT = rf"{_NUMBER}(?:\.\d{{2}})?"
_DOLLARS = rf"(?:USD\s*)?\$\s*(?P<amount>{_AMOUNT})"
_ASK_LABEL = (
    r"asking price|listed price|sale price|price|our price|dealer price|"
    r"internet price|selling price|advertised price"
)
_ASK = re.compile(rf"(?:(?:{_ASK_LABEL})\s*[:·]?\s*)?{_DOLLARS}", re.I)
_LABELED_ASK = re.compile(rf"(?:{_ASK_LABEL})\s*[:·]?\s*{_DOLLARS}", re.I)
_SOLD = re.compile(
    rf"(?:sold (?:for|at)|sold price|final sale price)\s*[:·]?\s*{_DOLLARS}"
    rf"(?:\s+(?:on\s+)?(?P<day>{_DATE}))?",
    re.I,
)
_SOLD_ON = re.compile(rf"^sold on (?P<day>{_DATE}) for {_DOLLARS}(?=$|[ .])", re.I)
_BID = re.compile(rf"(?:final bid|high bid|winning bid|bid to)\s*[:·]?\s*{_DOLLARS}", re.I)
_UNSOLD = re.compile(r"(?:reserve (?:was )?not met|not sold|unsold)[.!]?", re.I)
_OWNER = re.compile(
    r"(?:(?:carfax )?([0-9]{1,2})(?:[- ](?:previous|prior))?[- ]owners?|"
    r"(?:number of (?:previous )?owners|(?:previous )?owners)\s*:?\s*([0-9]{1,2})|"
    r"(?:carfax )?(?:single|one)[- ]owner(?: vehicle)?)",
    re.I,
)
_ACCIDENT = re.compile(
    r"(?:no|\d{1,2}) (?:accidents?(?: or damage)?|damage records?|damage)"
    r"(?: reported(?: (?:to|by) (?:carfax|autocheck))?)?|"
    r"(?:accident|damage)(?:(?: was)? reported| free)|"
    r"accident/damage\s*:\s*(?:none reported|reported)",
    re.I,
)
_USE = re.compile(
    r"(?:(?:use type|vehicle use|prior use|last owned in)\s*:\s*)?"
    r"(personal|commercial|fleet|rental|lease|taxi)(?: (?:vehicle|use))?",
    re.I,
)
_SERVICE = re.compile(
    r"(\d{1,3}) (?:service(?: history)?|maintenance) records?(?: reported)?|"
    r"(?:service(?: history)?|maintenance) records?\s*:\s*(\d{1,3})",
    re.I,
)
_TITLE_WORD = (
    r"clean|clear|salvage|rebuilt(?: salvage)?|reconstructed|branded|flood(?: damage)?|"
    r"lemon|junk|non[- ]repairable|parts only|certificate of destruction|bill of sale"
)
_TITLE = re.compile(
    rf"(?:title(?: (?:brand|type|status))?\s*:\s*(?:[A-Z]{{2}}\s*[-\u2013]\s*)?"
    rf"({_TITLE_WORD})(?: title)?|({_TITLE_WORD}) title)",
    re.I,
)
_DAMAGE = re.compile(
    r"(?:primary damage|damage(?: type)?)\s*:\s*"
    r"(front end|rear end|side|all over|mechanical|water/flood|flood|hail|"
    r"burn(?: engine| interior)?|"
    r"rollover|vandalism|undercarriage|normal wear|minor dents(?: and|/)scratches|collision|"
    r"theft|unknown|none|no damage)",
    re.I,
)
_PHOTOS = re.compile(r"(?:view |see |all )?(\d{1,4}) (?:photos?|images?|pictures?)", re.I)
_PHOTO_LABEL = re.compile(r"(?:photos?|images?)\s*(?:\((\d{1,4})\)|:\s*(\d{1,4}))", re.I)
_ROUNDED_MILES = re.compile(
    r"(?:(?:mileage|odometer)\s*:\s*)?(\d{1,3}(?:\.\d)?)k miles?(?: shown)?", re.I
)
_SELLER = re.compile(
    r"(?:(?:seller type|seller)\s*:\s*)?"
    r"(dealer(?:ship)?|private(?: seller| party)?|for sale by owner|auction(?: house)?)",
    re.I,
)
_PRICE_CHANGE = re.compile(
    rf"(?:price changed|reduced) from \$\s*({_AMOUNT}) to \$\s*({_AMOUNT})", re.I
)

type DateKind = Literal["auction date", "listing date", "page date", "sale date", "seen on listing"]
type SellerType = Literal["dealer", "auction", "private"]


class Observation(Frozen):
    ref: Ref
    day: date | None = None
    date_kind: DateKind | None = None
    event: str = "VIN appeared"
    miles: int | None = None
    exact_mileage: bool = True
    price: Decimal | None = None
    price_kind: Literal["ask", "sold", "bid"] | None = None
    price_change: tuple[Decimal, Decimal] | None = None
    location: str | None = None
    seller_type: SellerType | None = None
    photos: int | None = None
    title: str | None = None
    damage: str | None = None
    owners: int | None = None
    accident: str | None = None
    use_type: str | None = None
    service_records: int | None = None
    auction: bool = False
    salvage_venue: bool = False
    lot: str | None = None
    terms: tuple[str, ...] = ()
    description_flags: tuple[str, ...] = ()
    history_companies: tuple[str, ...] = ()
    dealer_id: str | None = None
    model_year: int | None = None
    live_listing: bool = False
    trim: str | None = None
    make: str | None = None
    model: str | None = None


def public_page(url: str) -> str | None:
    try:
        safe = _public_url(url)
    except ValueError:
        return None
    parts = urlsplit(safe)
    # Search results may be account pages, templates or contact links. None are evidence.
    if (
        len(safe) > 600
        or _NON_PAGE.search(unquote(parts.path))
        or has_contact(unquote(parts.query))
    ):
        return None
    return parts._replace(fragment="").geturl()


def mentioned_vins(text: str) -> set[str]:
    # Ignore pure words that happen to be 17 characters long.
    return {v for m in _VIN.finditer(text) if (v := normalize_vin(m[0])) and re.search(r"\d", v)}


def visible_lines(markdown: str) -> tuple[Line, ...]:
    # Only key/value tables with vehicle labels qualify. Inventory tables have many subjects.
    prepared = []
    for line in markdown.splitlines():
        row = cells(line.strip())
        if len(row) == 2 and _LABEL.fullmatch(label := clean(row[0])):
            prepared.append(f"{label.rstrip(':')}: {row[1]}")
        else:
            prepared.append(line)
    return lines("\n".join(prepared))


def fields(region: tuple[Line, ...]) -> tuple[str, ...]:
    text = tuple(p.strip() for line in region for p in pieces(line))
    joined = (
        f"{left.text.rstrip(':')}: {right.text}"
        for left, right in pairwise(region)
        if _LABEL.fullmatch(left.text) and not right.heading and not _LABEL.fullmatch(right.text)
    )
    return (*text, *joined)


def _bound(region: tuple[Line, ...], vin: str) -> bool:
    text = fields(region)
    return mentioned_vins(" ".join(text)) == {vin} and any(
        (m := _SUBJECT_VIN.match(p)) and normalize_vin(p[m.end() :]) == vin for p in text
    )


def subject_lines(doc: Document, vin: str, q: CarQuery) -> tuple[Line, ...]:
    data = visible_lines(doc.markdown)
    if vin not in mentioned_vins(" ".join(line.text for line in data)):
        return ()
    detail = autotrader_detail(data, q)
    if detail:
        start = data.index(detail.title)
        # Find the exact source region, including labelled sections broken up by headings.
        end = next(
            (
                i
                for i in range(start + 1, len(data))
                if _BOUNDARY.match(data[i].text) or (data[i].heading and identity(data[i].text, q))
            ),
            len(data),
        )
        region = data[start:end]
        if _bound(region, vin):
            return region
    for card in cards(data, q):
        region = (card.title, *card.details, *card.prose, *card.price_history)
        if _bound(region, vin):
            return region
    # Auction and forum headings often do not follow the retail card name grammar.
    end = next((i for i, line in enumerate(data) if _BOUNDARY.match(line.text)), len(data))
    region = data[:end]
    return region if _bound(region, vin) else ()


def day_from(value: str) -> date | None:
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%B %d %Y", "%b %d %Y"):
        try:
            return datetime.strptime(value.replace(",", ""), fmt).date()
        except ValueError:
            continue
    return None


def only[T](items: set[T]) -> T | None:
    return next(iter(items)) if len(items) == 1 else None


def matches(pattern: re.Pattern[str], text: tuple[str, ...]) -> tuple[re.Match[str], ...]:
    return tuple(m for piece in text if (m := pattern.fullmatch(piece)))


def count(number: str) -> int:
    return int(number.replace(",", ""))


def owners(text: tuple[str, ...]) -> int | None:
    return only({int(m[1] or m[2] or "1") for m in matches(_OWNER, text)})


def no_accident(label: str) -> bool:
    return label.casefold().startswith(("no ", "0 ", "accident free", "accident/damage: none"))


def _accident_badge(text: tuple[str, ...]) -> str | None:
    labels = tuple(dict.fromkeys(m[0].lower() for m in matches(_ACCIDENT, text)))
    if labels and all(no_accident(label) for label in labels):
        return labels[0]
    return only(set(labels))


def badges(text: tuple[str, ...]) -> dict[str, int | str | None]:
    return {
        "owners": owners(text),
        "accident": _accident_badge(text),
        "use_type": only({m[1].lower() for m in matches(_USE, text)}),
        "service_records": only({int(m[1] or m[2]) for m in matches(_SERVICE, text)}),
        "title": only({(m[1] or m[2]).capitalize() for m in matches(_TITLE, text)}),
    }


def _sales(text: tuple[str, ...]) -> tuple[re.Match[str], ...]:
    if matches(_UNSOLD, text):
        return ()
    return (*matches(_SOLD, text), *(m for p in text if (m := _SOLD_ON.match(p))))


def _date(
    doc: Document, text: tuple[str, ...], *, auction: bool
) -> tuple[date | None, DateKind | None]:
    today = doc.fetched_at.astimezone(_PACIFIC).date()
    events: dict[DateKind, set[date]] = {}
    if auction:
        for outcome in _sales(text):
            if outcome["day"] and (day := day_from(outcome["day"])) and day <= today:
                events.setdefault("auction date", set()).add(day)
    for m in matches(_LABEL_DATE, text):
        label = m["label"].lower()
        kind: DateKind = (
            ("auction date" if auction else "sale date")
            if label.startswith(("auction", "sale", "sold", "date sold"))
            else "listing date"
            if "list" in label or label.startswith("posted")
            else "page date"
        )
        if (day := day_from(m["day"])) and day <= today:
            events.setdefault(kind, set()).add(day)
    for kind in ("auction date", "sale date", "listing date", "page date"):
        if kind in events:
            day = only(events[kind])
            return (day, kind) if day else (None, None)
    published = doc.meta.get("published_time", "")
    if (day := day_from(published[:10])) and day <= today:
        return day, "page date"
    # A current price can establish that a listing was visible today. Archived lots
    # and generic VIN references need their own date to enter temporal calculations.
    if (
        not auction
        and matches(_ASK, text)
        and not any(
            re.fullmatch(r"sold|listing removed|no longer available|sale ended", s, re.I)
            for s in text
        )
    ):
        return today, "seen on listing"
    return None, None


def _price(text: tuple[str, ...], auction: bool) -> dict[str, object]:
    asks = (matches(_LABELED_ASK, text) or matches(_ASK, text)) if not auction else ()
    for kind, candidates in (("sold", _sales(text)), ("bid", matches(_BID, text)), ("ask", asks)):
        prices = {Decimal(m["amount"].replace(",", "")) for m in candidates}
        if prices:
            price = only(prices)
            return {"price": price, "price_kind": kind if price is not None else None}
    return {}


def _seller(text: tuple[str, ...], auction: bool) -> SellerType | None:
    types = {m[1].lower() for m in matches(_SELLER, text)}
    if len(types) != 1:
        return "auction" if auction else None
    seller = types.pop()
    if seller in {"dealer", "dealership"}:
        return "dealer"
    return "auction" if seller.startswith("auction") else "private"


def _location(region: tuple[Line, ...], text: tuple[str, ...]) -> str | None:
    names = private_names(line.text for line in region)
    return only(
        {
            m[1].rsplit(",", 1)[0] + ", " + m[1].rsplit(",", 1)[1].strip().upper()
            for m in matches(_LOCATION, text)
            if not mentions_private_name(m[1], names)
        }
    )


def projection(doc: Document, region: tuple[Line, ...], url: str) -> Observation | None:
    names = private_names(line.text for line in region)
    slug = re.sub(r"[-_+/]+", " ", unquote(urlsplit(url).path))
    if mentions_private_name(slug, names):
        return None
    host = urlsplit(url).hostname or ""
    text = fields(region)
    auction = bool(
        "/lot/" in urlsplit(url).path
        or host.removeprefix("www.")
        in {
            "bringatrailer.com",
            "carsandbids.com",
            "autoauctionhistory.com",
            "copart.com",
            "iaai.com",
            "stat.vin",
            "bid.cars",
            "bidhistory.org",
        }
        or any(m["label"].lower().startswith("auction") for m in matches(_LABEL_DATE, text))
        or (matches(_SELLER, text) and _seller(text, False) == "auction")
    )
    day, kind = _date(doc, text, auction=auction)
    mileage = {count(m[1]) for pattern in (_MILES, _LABEL_MILES) for m in matches(pattern, text)}
    rounded = (
        {int(Decimal(m[1]) * 1000) for m in matches(_ROUNDED_MILES, text)} if not mileage else set()
    )
    # Kilometre readings are kept separate from exact mile observations by omitting them.
    exact = (
        not rounded
        and not matches(_KM, text)
        and not any(
            re.search(r"\b(?:not actual|exempt|TMU|true mileage unknown)\b", part, re.I)
            for part in text
        )
    )
    changes = {
        (Decimal(m[1].replace(",", "")), Decimal(m[2].replace(",", "")))
        for m in matches(_PRICE_CHANGE, text)
    }
    seller = _seller(text, auction)
    dealer = dealer_id(region) if not auction and seller != "private" else None
    model = identity(region[0].text, CarQuery(kind="listings"))
    live = bool(model and not auction and not any(INACTIVE.fullmatch(part) for part in text))
    return Observation(
        ref=Ref(
            source=host.removeprefix("www."),
            url=url,
            read_at=doc.fetched_at,
            locator="Public page section showing the full VIN",
            published_on=day if kind == "page date" else None,
        ),
        day=day,
        date_kind=kind,
        event="Auction appearance" if auction else "Listing",
        miles=only(mileage or rounded),
        exact_mileage=exact,
        location=_location(region, text),
        seller_type="dealer" if dealer else seller,
        dealer_id=dealer,
        description_flags=description_terms(region) if not auction else (),
        history_companies=history_companies(region) if not auction else (),
        model_year=model.year if model else None,
        trim=model.trim if model else None,
        make=model.make if model else None,
        model=model.model if model else None,
        live_listing=live,
        auction=auction,
        price_change=only(changes),
        salvage_venue=host.removeprefix("www.") in {"copart.com", "iaai.com"},
        damage=only({m[1].lower() for m in matches(_DAMAGE, text)}),
        photos=only(
            {
                *(int(m[1]) for m in matches(_PHOTOS, text)),
                *(int(m[1] or m[2]) for m in matches(_PHOTO_LABEL, text)),
            }
        ),
        **badges(text),
        **_price(text, auction),
    )


def report_link(region: tuple[Line, ...], listing_url: str, vin: str) -> str | None:
    for line in region:
        named = re.search(
            r"\b(?:carfax|autocheck|free (?:vehicle )?history report)\b", line.text, re.I
        )
        for href in line.links:
            try:
                url = public_page(urljoin(listing_url, href))
            except ValueError:
                continue
            if not url:
                continue
            parts = urlsplit(url)
            host = (parts.hostname or "").removeprefix("www.")
            path = parts.path.lower()
            sponsored = (
                host == "carfax.com"
                and path.startswith(("/vehiclehistory/p/report.", "/vehiclehistory/ar"))
            ) or (
                host == "autocheck.com"
                and path.startswith(("/vehiclehistory/report", "/vehiclehistory/autocheck/"))
            )
            if sponsored and (named or vin in mentioned_vins(unquote(url))):
                return url
            # A dealer can sponsor a report from another publisher. Require both an
            # explicit free-report label and a detail path before making the single read.
            if (
                len(line.links) == 1
                and re.search(r"\bfree (?:vehicle )?history report\b", line.text, re.I)
                and re.search(r"/(?:reports?|(?:vehicle[-/]?)history)/[^/]+/?$", path)
            ):
                return url
    return None


def from_row(row: Row) -> Observation:
    """Keep existing provider facts in the same timeline as web discoveries."""
    from hearth.offers.cars.history.summary import past_auction, val, values  # noqa: PLC0415

    fields = values(row)
    ref = row.refs[0]
    auction = bool(val(fields, "venue"))
    day = day_from(val(fields, "event_date")) if past_auction(row) else None
    date_kind: DateKind | None = "auction date" if day else None
    if (
        not auction
        and row.kind == "listing"
        and val(fields, "listing_state") not in {"sold", "ended", "inactive"}
    ):
        day, date_kind = ref.read_at.astimezone(_PACIFIC).date(), "seen on listing"
    price = None
    price_kind: Literal["sold", "ask", "bid"] | None = None
    prices: tuple[tuple[str, Literal["sold", "ask", "bid"]], ...] = (
        ("sold_price_usd", "sold"),
        ("ask_usd", "ask"),
        ("final_bid_usd", "bid"),
        ("high_bid_usd", "bid"),
    )
    for field, kind in prices:
        if field in fields:
            price, price_kind = Decimal(val(fields, field)), kind
            break
    mileage = {int(c.value) for c in row.claims if c.field == "miles" and mileage_interval(c)}
    seller_hint = val(fields, "seller_type").lower()
    seller_type = _seller((seller_hint,), auction)
    loc = val(fields, "location")
    photos = val(fields, "photo_count")
    lot = val(fields, "lot_id")
    terms = tuple(
        filter(
            None,
            (
                "final bid Hidden" if val(fields, "final_bid_visibility") == "Hidden" else "",
                val(fields, "reserve_label"),
                val(fields, "service_records_label"),
                f"listing reports {open_count} open recalls"
                if (open_count := val(fields, "reported_open_recalls")).isdigit()
                else "",
                f"publisher reports mileage inconsistency {month}"
                if re.fullmatch(r"\d{4}-\d{2}", month := val(fields, "mileage_inconsistency_month"))
                else "",
            ),
        )
    )
    return Observation(
        ref=ref,
        day=day,
        date_kind=date_kind,
        event="Auction appearance" if auction else "Listing",
        auction=auction,
        model_year=int(year) if (year := val(fields, "year")).isdigit() else None,
        salvage_venue=val(fields, "venue").lower() in {"copart", "iaa", "iaai"},
        miles=only(mileage),
        exact_mileage=bool(
            not uncertain_odometer(row)
            and len(mileage) == 1
            and all(
                c.qualifier is None or "rounded" not in c.qualifier
                for c in row.claims
                if c.field == "miles"
            )
        ),
        price=price,
        price_kind=price_kind,
        location=loc if _LOCATION.fullmatch(loc) else None,
        seller_type=seller_type,
        photos=int(photos) if photos.isdigit() else None,
        title=val(fields, "title_label") or None,
        damage=val(fields, "primary_damage") or val(fields, "damage") or None,
        owners=int(val(fields, "owners")) if val(fields, "owners").isdigit() else None,
        accident=val(fields, "accident_label") or None,
        use_type=val(fields, "use_type") or None,
        service_records=int(records[1] or records[2])
        if (records := _SERVICE.fullmatch(val(fields, "service_records_label")))
        else None,
        lot=lot if re.fullmatch(r"[0-9]{1,16}", lot) else None,
        terms=terms,
    )
