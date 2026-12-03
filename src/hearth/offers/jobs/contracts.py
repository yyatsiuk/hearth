"""Values one job call passes between reading, joining, checking and the reply."""

from datetime import date
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import ConfigDict, Field, StrictInt, StrictStr, field_validator, model_validator

from hearth.models import Frozen
from hearth.offers.cars.contracts import LIMIT_CAP, Coverage, Ref
from hearth.tools.caller import arg

Period = Literal["year", "month", "week", "day", "hour"]
Sort = Literal["newest", "pay"]
Status = Literal["match", "out", "closed"]
DEFAULT_LIMIT = 10
# A city means its area: Redmond and Bellevue were "elsewhere" for Seattle (2026-11-26).
AREA_MI = 25
_WORDS = r"^[A-Za-z0-9][A-Za-z0-9 .,&/+#'()-]{0,79}$"


class Place(Frozen):
    """Where the caller wants to work: a city with its state, a state, remote, or a city with
    its state or remote ("San Francisco, CA or remote")."""

    city: Annotated[str, Field(min_length=2, max_length=40)] | None = None
    state: Annotated[str, Field(pattern=r"^[A-Z]{2}$")] | None = None
    remote: bool = False

    @model_validator(mode="after")
    def _one_shape(self) -> Self:
        if (not self.state and not self.remote) or (self.remote and self.state and not self.city):
            raise ValueError("use City, ST, a state or remote")
        return self

    @property
    def label(self) -> str:
        if self.remote and not self.city:
            return "remote"
        named = f"{self.city}, {self.state}" if self.city else str(self.state)
        return f"{named} or remote" if self.remote else named


class JobQuery(Frozen):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    query: Annotated[StrictStr, Field(pattern=_WORDS)]
    employer: Annotated[StrictStr, Field(pattern=_WORDS)] | None = None
    place: Place | None = None
    # None: a city's 25-mile area; 0: the city alone.
    radius_mi: Annotated[StrictInt, Field(ge=0, le=200)] | None = None
    min_pay: Annotated[Decimal, Field(ge=0, le=10_000_000, allow_inf_nan=False)] | None = None
    start: date | None = None
    features: Annotated[tuple[str, ...], Field(max_length=6)] = ()
    limit: Annotated[StrictInt, Field(ge=1, le=LIMIT_CAP)] = DEFAULT_LIMIT
    sort: Sort = "newest"

    @field_validator("query", "employer")
    @classmethod
    def _spaces(cls, value: str | None) -> str | None:
        return " ".join(value.split()) if value is not None else None

    @field_validator("features")
    @classmethod
    def _features(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        cleaned = tuple(" ".join(item.split()) for item in value)
        if not all(1 <= len(item) <= 40 and item.isprintable() for item in cleaned):
            raise ValueError("use short words such as staff, python or new grad")
        return tuple(dict.fromkeys(cleaned))

    @model_validator(mode="after")
    def _radius(self) -> Self:
        if self.radius_mi is not None and (self.place is None or self.place.city is None):
            raise ValueError(f"{arg('radius_mi')} needs a City, ST {arg('destination')}")
        return self

    @property
    def area_mi(self) -> int | None:
        """Straight-line miles around the asked city; None without a city."""
        if self.place is None or self.place.city is None:
            return None
        return AREA_MI if self.radius_mi is None else self.radius_mi

    @property
    def label(self) -> str:
        parts = [self.query]
        if self.employer:
            parts.append(f"at {self.employer}")
        if self.place:
            area = self.area_mi
            parts.append(f"within {area} mi of {self.place.label}" if area else self.place.label)
        return " · ".join((*parts, *self.features))


class Pay(Frozen):
    """Pay as the posting states it, with the numbers read from that statement."""

    text: str
    low: Decimal | None = None
    high: Decimal | None = None
    period: Period = "year"
    currency: str = "USD"
    # "Starting at $89,508": the low end only; the top of the range is not stated.
    open_top: bool = False
    # Read from the posting's own record or page, not from the list it was found in.
    from_posting: bool = False
    # "up to $295,000 a year": a ceiling the posting states apart from its base range.
    ceiling: str | None = None
    # Ranges the posting states for several places when the asked one cannot be told.
    several: tuple[str, ...] = ()
    # Where the shown figure came from when it replaced a job site's chip.
    basis: str | None = None


class Posting(Frozen):
    """One posting as one source lists it."""

    source: str
    title: str
    employer: str | None
    url: str
    ref: Ref
    place: str | None = None
    remote: bool = False
    pay: Pay | None = None
    posted: date | None = None
    closes: date | None = None
    # The employer's own board (Greenhouse, Lever, Ashby) or the official federal record.
    own: bool = False
    # An employer detail URL explicitly linked by this listing.
    employer_url: str | None = None
    # Why the list itself says the posting is no longer open.
    closed: str | None = None
    grade: str | None = None
    # The department or team an employer's board files the posting under.
    team: str | None = None
    # The posting's whole description was read (an employer's board), not only a listing.
    described: bool = False
    # Which asked features and kind words the whole description shows.
    found: tuple[str, ...] = ()
    # The fewest years of experience the description asks for.
    experience: int | None = None
    # Words the source shows about the posting beyond its title, for `features` only.
    text: str = ""
    ident: str | None = None

    @field_validator("title")
    @classmethod
    def _title(cls, value: str) -> str:
        return " ".join(value.split())


class Job(Frozen):
    """One distinct posting after joining, its listings in link order, and how it fits."""

    key: str
    postings: tuple[Posting, ...]
    status: Status
    reason: str | None = None
    # The title holds every query word but one, and its text holds that one.
    close: bool = False
    # Days since the posting's date in link order, when it states one.
    age_days: int | None = None


class SourceLine(Frozen):
    source: str
    read: int
    matched: int
    # The count the source states for the search or board; None when it states none, or
    # when it states fewer than were read (Indeed: "8 of 5", 2026-11-26).
    total: int | None = None
    pages: int = 1
    # What of the source was not read and why: "page 2 not read: needs a sign-in".
    unread: tuple[str, ...] = ()


class Summary(Frozen):
    count: int
    with_pay: int
    # Rows the median and the middle half rest on, and why the other stated pay was left out.
    rested_on: int = 0
    apart: tuple[tuple[str, int], ...] = ()
    # Contract or per diem rows, stated apart: count and the range of their figures.
    contract: tuple[int, str] | None = None
    median: Decimal | None = None
    low_quartile: Decimal | None = None
    high_quartile: Decimal | None = None
    newest: date | None = None
    oldest: date | None = None


class JobReport(Frozen):
    query: JobQuery
    read: int
    distinct: int
    matched: int
    with_pay: int
    jobs: tuple[Job, ...]
    summary: Summary | None
    left_out: tuple[tuple[str, int], ...]
    sources: tuple[SourceLine, ...]
    coverage: tuple[Coverage, ...]
    notes: tuple[str, ...] = ()
    close: int = 0
    # With no match: the titles read closest to the query, each with its source.
    near: tuple[tuple[str, str], ...] = ()
    # Reads of shown postings' own records or pages for the pay their list did not state.
    posting_reads: tuple[Coverage, ...] = ()
    pay_read: int = 0
    # Rows priced from another posting of the same employer whose chip was the same.
    pay_same: int = 0
    # With features asked: distinct postings whose whole description was read, of those judged.
    described: tuple[int, int] | None = None
