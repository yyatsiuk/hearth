"""Network-free request and attributed evidence contracts."""

import json
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Annotated, Literal, Protocol, Self
from urllib.parse import SplitResult, unquote, unquote_plus, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

from pydantic import (
    AfterValidator,
    AwareDatetime,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    ValidationInfo,
    field_validator,
    model_validator,
)

from hearth.models import Document, Frozen
from hearth.offers.cars.privacy import contact_path
from hearth.offers.cars.vin import join_vin, normalize_vin
from hearth.text.urls import _tracking

Kind = Literal["listings", "value", "facts", "history", "compare"]
ListingSort = Literal["price", "mileage", "year", "distance", "value"]
Market = Literal["new", "used", "enthusiast", "salvage"]
SaleState = Literal["active", "sold"]
Topic = Literal[
    "price",
    "median",
    "fair",
    "guide",
    "depreciation",
    "msrp",
    "incentives",
    "ownership_cost",
    "decode",
    "recalls",
    "complaints",
    "problems",
    "investigations",
    "safety",
    "economy",
    "listing",
    "sale",
    "salvage",
    "reports",
]

_TOPICS: dict[Kind, frozenset[Topic]] = {
    "value": frozenset(
        ("price", "median", "fair", "guide", "depreciation", "msrp", "incentives", "ownership_cost")
    ),
    "facts": frozenset(
        ("decode", "recalls", "complaints", "investigations", "safety", "economy", "problems")
    ),
    "history": frozenset(("listing", "sale", "salvage", "reports")),
}
_HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_LOCAL_SUFFIXES = {"arpa", "example", "internal", "invalid", "local", "localhost", "onion", "test"}
_SENSITIVE_PARAMS = {
    "accesstoken",
    "authorization",
    "authtoken",
    "apikey",
    "email",
    "licenseplate",
    "password",
    "phone",
    "phonenumber",
    "plate",
    "session",
    "sessionid",
    "token",
}
_PRIVATE_FIELDS = _SENSITIVE_PARAMS | {
    "seller",
    "sellername",
    "sellerhandle",
    "selleraddress",
    "selleremail",
    "sellerphone",
    "bidder",
    "biddername",
    "bidderhandle",
    "ownername",
    "ownersname",
    "streetaddress",
}
_UNSAFE_URL = re.compile(r'[^\x21-\x7e]|[<>"`\\]|%(?![0-9a-fA-F]{2})')
_UNSAFE_DECODED = re.compile(r"[\x00-\x1f\x7f\\]")
_PACIFIC = ZoneInfo("America/Los_Angeles")
_Bounds = tuple[StrictInt | None, StrictInt | None]
_FiniteDecimal = Annotated[Decimal, Field(strict=True, allow_inf_nan=False)]
_Count = Annotated[StrictInt, Field(ge=0)]


def _required_text(value: str) -> str:
    if not value.strip():
        raise ValueError("must be nonempty")
    return value


def _selector(value: str) -> str:
    value = value.strip()
    if not 1 <= len(value) <= 80 or not value.isprintable():
        raise ValueError("use 1 to 80 printable characters")
    return value


def _utc(value: datetime) -> datetime:
    return value.astimezone(UTC)


def _public_parts(url: str) -> SplitResult:
    message = "use a public HTTPS URL without credentials or a nonstandard port"
    if _UNSAFE_URL.search(url) or _UNSAFE_DECODED.search(unquote(url)):
        raise ValueError(message)
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        authority = parts.netloc.lower()
        if authority not in {host, f"{host}:443"}:
            raise ValueError(message)
    except ValueError:
        raise ValueError(message) from None
    labels = host.split(".")
    # Every supported provider uses a DNS name. Reject literal and browser shorthand IPs.
    if (
        parts.scheme != "https"
        or len(labels) < 2
        or len(host) > 253
        or not labels[-1][0:1].isalpha()
        or labels[-1] in _LOCAL_SUFFIXES
        or not all(_HOST_LABEL.fullmatch(label) for label in labels)
    ):
        raise ValueError(message)
    return parts


def _clean_parameters(text: str) -> str:
    kept: list[str] = []
    for part in text.split("&"):
        name = re.sub(r"[^a-z0-9]", "", unquote_plus(part.split("=", 1)[0]).lower())
        if name in _SENSITIVE_PARAMS:
            raise ValueError("remove private parameters from the public URL")
        if part and not _tracking(part):
            kept.append(part)
    return "&".join(kept)


def _public_url(url: str) -> str:
    parts = _public_parts(url)
    if contact_path(parts.path):
        raise ValueError("remove contact text from the public URL")
    assert parts.hostname is not None
    # Keep identity-bearing fragments and the publisher's encoding of supported filters.
    return urlunsplit(
        (
            "https",
            parts.hostname,
            parts.path or "/",
            _clean_parameters(parts.query),
            _clean_parameters(parts.fragment),
        )
    )


def _url_vins(url: str) -> set[str]:
    parts = urlsplit(url)
    vins = {vin for token in unquote(parts.path).split("/") if (vin := join_vin(token))}
    for text in (parts.query, parts.fragment):
        for item in text.split("&"):
            key, _, value = item.partition("=")
            if unquote_plus(key).lower() == "vin" and (vin := normalize_vin(unquote_plus(value))):
                vins.add(vin)
    return vins


_Text = Annotated[StrictStr, AfterValidator(_required_text)]
_Selector = Annotated[StrictStr, AfterValidator(_selector)]
_PublicURL = Annotated[StrictStr, AfterValidator(_public_url)]
_UTCDateTime = Annotated[AwareDatetime, AfterValidator(_utc)]


# Rows a reply shows at most; the cap protects the reply size.
LIMIT_CAP = 20


class CarQuery(Frozen):
    model_config = ConfigDict(hide_input_in_errors=True)

    kind: Kind
    make: _Selector | None = None
    model: _Selector | None = None
    trim: _Selector | None = None
    years: _Bounds | None = None
    price_usd: _Bounds | None = None
    miles: _Bounds | None = None
    zip: Annotated[StrictStr, Field(pattern=r"^[0-9]{5}$")] | None = None
    place: (
        Annotated[StrictStr, Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*-[a-z]{2}$", max_length=80)]
        | None
    ) = None
    radius_mi: Annotated[StrictInt, Field(ge=1, le=3000)] | None = None
    market: Market | None = None
    state: SaleState | None = None
    vin: StrictStr | None = None
    urls: Annotated[tuple[_PublicURL, ...], Field(min_length=1, max_length=5)] | None = None
    topic: Topic | None = None
    limit: Annotated[StrictInt, Field(ge=1, le=LIMIT_CAP)] = 5
    sort: ListingSort | None = None

    @field_validator("years", "price_usd", "miles")
    @classmethod
    def _ordered_bounds(cls, value: _Bounds | None, info: ValidationInfo) -> _Bounds | None:
        if value is None:
            return None
        lo, hi = value
        if lo is None and hi is None:
            raise ValueError("supply at least one bound")
        if lo is not None and hi is not None and lo > hi:
            raise ValueError("the lower bound must be at most the upper bound")
        if info.field_name == "years":
            # The current year remains current in the US through the end of Dec 31 Pacific.
            latest = datetime.now(_PACIFIC).year + 2
            if any(year is not None and not 1886 <= year <= latest for year in value):
                raise ValueError(f"use model years from 1886 through {latest}")
        elif any(bound is not None and bound < 0 for bound in value):
            raise ValueError("use nonnegative bounds")
        return value

    @field_validator("vin")
    @classmethod
    def _vin_syntax(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if (vin := normalize_vin(value)) is None:
            raise ValueError("use a full 17-character VIN, or select by a public vehicle URL")
        return vin

    @field_validator("urls")
    @classmethod
    def _distinct_urls(cls, value: tuple[str, ...] | None) -> tuple[str, ...] | None:
        if value is not None and len(set(value)) != len(value):
            raise ValueError("provide distinct URLs")
        return value

    @model_validator(mode="after")
    def _validate_scope(self) -> Self:
        if self.radius_mi is not None and self.zip is None:
            raise ValueError("radius_mi requires zip")
        if self.sort is not None and self.kind != "listings":
            raise ValueError("sort is available for listings")
        if self.topic is not None and self.topic not in _TOPICS.get(self.kind, frozenset()):
            raise ValueError(f"change topic or kind: {self.topic} is unavailable for {self.kind}")
        self._validate_selector()
        self._validate_vin_urls()
        return self

    def _validate_selector(self) -> None:
        if self.kind == "facts" and self.topic == "problems":
            if not (self.vin or self._has_model) or self.urls or self.trim:
                raise ValueError("problems requires a VIN or make and model, without URLs or trim")
            return
        if self.kind == "compare" and (
            (self.urls is not None and len(self.urls) < 2) or not (self.urls or self.vin)
        ):
            raise ValueError("compare requires 2 to 5 urls, or vin alone to discover offers")
        if self.kind == "facts" and not (self.vin or self.urls):
            if self.effective_topic == "decode":
                raise ValueError("decode requires vin or a vehicle url")
            if not self._has_model or not self.years or self.years[0] != self.years[1]:
                raise ValueError("facts requires vin, urls, or make, model and one year")
        if (
            self.kind in {"history", "value"}
            and self.effective_topic not in {"reports", "fair"}
            and not (self.vin or self.urls or self._has_model)
        ):
            raise ValueError(f"{self.kind} requires vin, urls, or make and model")

    def _validate_vin_urls(self) -> None:
        if self.vin is None or self.urls is None:
            return
        urls = self.urls
        if self.kind == "value":
            if self.effective_topic == "median":
                return
            if self.effective_topic in {"fair", "price"}:
                urls = urls[:1]  # Subsequent pages can supply other vehicles.
        if any(_url_vins(url) - {self.vin} for url in urls):
            raise ValueError("change vin or urls: a URL identifies a different VIN")

    @property
    def _has_model(self) -> bool:
        return self.make is not None and self.model is not None

    @property
    def effective_topic(self) -> Topic | None:
        if self.topic is not None:
            return self.topic
        if self.kind == "value":
            return "fair" if self.vin or (self.urls and not self._has_model) else "guide"
        if self.kind == "facts":
            return "decode" if self.vin else "recalls"
        return "listing" if self.kind == "history" else None

    @property
    def effective_market(self) -> Market | None:
        return self.market or ("used" if self.kind == "listings" else None)

    @property
    def effective_state(self) -> SaleState | None:
        return self.state or ("active" if self.kind == "listings" else None)


class ReadTarget(Frozen):
    source: _Text
    url: _PublicURL
    role: Literal["subject", "inventory", "detail", "record", "guide", "terms"]


CALLER_SOURCE = "caller"
CALLER_REF = "hearth:caller"


class Ref(Frozen):
    source: _Text
    url: StrictStr
    read_at: _UTCDateTime
    locator: _Text
    published_on: date | None = None

    @field_validator("url")
    @classmethod
    def _provenance_url(cls, value: str, info: ValidationInfo) -> str:
        if value == CALLER_REF and info.data.get("source") == CALLER_SOURCE:
            return value
        return _public_url(value)


class Claim(Frozen):
    field: _Text
    value: StrictStr | StrictInt | _FiniteDecimal | StrictBool
    unit: Literal["USD", "mi", "MPG_US", "percent", "months", "days", "stars", "count", "L"] | None
    refs: Annotated[tuple[Ref, ...], Field(min_length=1)]
    qualifier: StrictStr | None = None

    @model_validator(mode="after")
    def _check_value(self) -> Self:
        if re.sub(r"[^a-z0-9]", "", self.field.lower()) in _PRIVATE_FIELDS:
            raise ValueError("omit private seller and bidder details from claims")
        if (self.field.endswith("_usd") or self.unit == "USD") and (
            self.unit != "USD" or type(self.value) not in (int, Decimal)
        ):
            raise ValueError("USD claims require an integer or finite Decimal and unit USD")
        return self


class Row(Frozen):
    key: _Text
    kind: Literal["listing", "lot", "record", "guide", "offer", "analysis"]
    refs: tuple[Ref, ...]
    claims: tuple[Claim, ...]


class Coverage(Frozen):
    source: _Text
    url: _PublicURL
    read_at: _UTCDateTime | None
    status: Literal[
        "ok",
        "partial",
        "empty",
        "refused",
        "paywall",
        "not_found",
        "error",
        "unsupported",
        "skipped",
    ]
    reason: StrictStr
    human_action: StrictStr | None = None
    source_total: _Count | None = None


class Batch(Frozen):
    rows: tuple[Row, ...]
    coverage: tuple[Coverage, ...]
    followups: tuple[ReadTarget, ...] = ()
    unavailable_keys: tuple[str, ...] = ()


class Report(Frozen):
    rows: tuple[Row, ...]
    coverage: tuple[Coverage, ...]
    eligible: _Count
    shown: _Count
    excluded: tuple[tuple[_Text, _Count], ...]
    sources: tuple[Ref, ...]
    message: _Text | None = None


class Provider(Protocol):
    @property
    def key(self) -> str: ...

    def matches(self, url: str) -> bool: ...

    def targets(self, q: CarQuery) -> tuple[ReadTarget, ...]: ...

    def parse(self, q: CarQuery, target: ReadTarget, doc: Document) -> Batch: ...


def _exact_json(value: object) -> str:
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("report contains a non-finite decimal")
        return str(value)
    if isinstance(value, dict):
        return "{" + ",".join(f"{json.dumps(k)}:{_exact_json(v)}" for k, v in value.items()) + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(map(_exact_json, value)) + "]"
    if isinstance(value, (date, datetime)):
        value = value.isoformat()
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def report_json(report: Report) -> str:
    """Serialize JSON number tokens without Pydantic's Decimal-to-string or a float hop."""
    exclude = {"message"} if report.message is None else None
    return _exact_json(report.model_dump(mode="python", exclude=exclude))


Read = Callable[[ReadTarget], Awaitable[Document]]


class CarArgumentError(ValueError):
    """Fixed text that may be returned without echoing argument contents."""
