"""The `hearth offers` command group and the two older hidden commands, `availability` and
`cars`. hearth.offers.register() hands them to the command line (hearth/registry.py)."""

from collections.abc import Callable
from functools import partial, update_wrapper
from typing import Annotated, Any

import typer

from hearth.offers.availability.types import KIND_HELP, CarClass, Kind, Order
from hearth.offers.cars.contracts import Kind as CarKind
from hearth.offers.cars.contracts import ListingSort, Market, SaleState
from hearth.offers.cli_cars import with_selector_help
from hearth.offers.schema import CAR_TOPICS, FAMILY_KINDS, PUBLIC_KINDS
from hearth.offers.schema import DESCRIPTION as OFFERS_DESCRIPTION
from hearth.registry import CliCommand, CliGroup

offers_app = typer.Typer(no_args_is_help=True, help=OFFERS_DESCRIPTION)


def _reply(name: str, arguments: dict[str, Any], *, json_output: bool = False) -> None:
    # The command line is loaded whole by the time one of its commands runs.
    from hearth.cli.common import _reply as send  # noqa: PLC0415

    send(name, arguments, json_output=json_output)


def availability(  # noqa: PLR0913, PLR0917 - public lookup options
    kind: Kind,
    destination: str,
    start: Annotated[str, typer.Option()],
    end: str | None = None,
    origin: str | None = None,
    adults: int = 1,
    compare: bool = False,
    sort: Order = "price",
    limit: int = 5,
    max_stops: int | None = None,
    max_price: Annotated[
        float | None,
        typer.Option(help="Per fare, vehicle total or average night. Train GBP, others USD."),
    ] = None,
    free_cancellation: bool = False,
    min_rating: float | None = None,
    breakfast: bool = False,
    property_name: str | None = None,
    distance_m: int | None = None,
    pickup_hour: int = 12,
    dropoff_hour: int = 12,
    car_class: Annotated[CarClass | None, typer.Option(case_sensitive=False)] = None,
) -> None:
    _reply("offers", locals())


def _car_range(value: str | None, flag: str) -> tuple[int | None, int | None] | None:
    if value is None:
        return None
    low, sep, high = value.partition(":")
    try:
        if not sep:
            number = int(low)
            return number, number
        return int(low) if low else None, int(high) if high else None
    except ValueError:
        raise typer.BadParameter(
            "Use an integer or an inclusive LOW:HIGH range.", param_hint=flag
        ) from None


def cars(  # noqa: PLR0913, PLR0917 - public car query selectors
    kind: CarKind,
    make: str | None = None,
    model: str | None = None,
    trim: str | None = None,
    years: Annotated[str | None, typer.Option(help="A year or inclusive LOW:HIGH.")] = None,
    price_usd: Annotated[str | None, typer.Option(help="Cash USD bounds, e.g. :25000.")] = None,
    miles: Annotated[str | None, typer.Option(help="Inclusive mileage bounds.")] = None,
    zip: Annotated[
        str | None, typer.Option("--destination", "--zip", help="US ZIP code or City, ST.")
    ] = None,
    radius_mi: int | None = None,
    market: Market | None = None,
    state: SaleState | None = None,
    vin: Annotated[list[str] | None, typer.Option("--vin", help="Repeat for compare.")] = None,
    urls: Annotated[
        list[str] | None, typer.Option("--url", help="Repeat for multiple sources.")
    ] = None,
    topic: str | None = None,
    sort: ListingSort | None = None,
    limit: Annotated[
        int | None,
        typer.Option(help="Defaults to 10 for listings, 5 otherwise. At most 20; more is capped."),
    ] = None,
    json_output: Annotated[bool, typer.Option("--json")] = False,
    min_price: Annotated[int | None, typer.Option(help="Minimum cash price in USD.")] = None,
    max_price: Annotated[
        int | None, typer.Option(help="Maximum cash USD, or the ask for an attribute-only check.")
    ] = None,
    distance_m: Annotated[int | None, typer.Option(hidden=True)] = None,
) -> None:
    """Research US cars for sale, prices, history and model facts."""
    arguments = locals().copy()
    arguments.pop("json_output")
    arguments["vin"] = vin[0] if vin and len(vin) == 1 else None
    if vin and len(vin) > 1:
        arguments["vins"] = vin
    for name, value in (("years", years), ("price_usd", price_usd), ("miles", miles)):
        arguments[name] = _car_range(value, "--" + name.replace("_", "-"))
    arguments["destination"] = arguments.pop("zip")
    _reply("offers", arguments, json_output=json_output)


def homes(  # noqa: PLR0913, PLR0917 - public home query selectors
    kind: str,
    destination: Annotated[str, typer.Option(help="ZIP, City, ST or Neighbourhood, City, ST.")],
    radius_mi: Annotated[int | None, typer.Option(help="Miles around a ZIP.")] = None,
    beds: Annotated[
        str | None, typer.Option(help="Bedrooms: 2, or LOW:HIGH such as 3: (0 is a studio).")
    ] = None,
    baths: Annotated[float | None, typer.Option(help="At least this many baths.")] = None,
    features: Annotated[
        list[str] | None, typer.Option("--features", help="Words every listing must show.")
    ] = None,
    min_price: Annotated[int | None, typer.Option(help="USD; monthly for rent.")] = None,
    max_price: Annotated[int | None, typer.Option(help="USD; monthly for rent.")] = None,
    state: Annotated[SaleState | None, typer.Option(help="home_sale: active or sold.")] = None,
    sort: Annotated[str | None, typer.Option(help="price, newest or price_per_sqft.")] = None,
    limit: Annotated[int | None, typer.Option(help="Rows shown; at most 20.")] = None,
    json_output: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Find US homes for rent or for sale across several listing sites."""
    arguments = locals().copy()
    arguments.pop("json_output")
    arguments["beds"] = _car_range(beds, "--beds")
    _reply("offers", arguments, json_output=json_output)


def home_check(  # noqa: PLR0913, PLR0917 - public home check selectors
    kind: str,
    url: Annotated[str | None, typer.Option("--url", help="One listing address.")] = None,
    destination: Annotated[
        str | None, typer.Option(help="ZIP, City, ST or Neighbourhood, City, ST.")
    ] = None,
    radius_mi: Annotated[int | None, typer.Option(help="Miles around a ZIP.")] = None,
    beds: Annotated[int | None, typer.Option(help="Bedrooms (0 is a studio).")] = None,
    baths: float | None = None,
    sqft: Annotated[int | None, typer.Option(help="Square feet.")] = None,
    max_price: Annotated[
        int | None, typer.Option(help="The asked rent (monthly) or price.")
    ] = None,
    topic: Annotated[str | None, typer.Option(help="rent (default) or sale.")] = None,
    limit: Annotated[int | None, typer.Option(help="Comparables shown; 5 by default.")] = None,
    json_output: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Check one home's asked rent or price against comparable listings."""
    arguments = locals().copy()
    arguments.pop("json_output")
    arguments["urls"] = [arguments.pop("url")] if url else None
    _reply("offers", arguments, json_output=json_output)


def product(  # noqa: PLR0913, PLR0917 - public product query selectors
    kind: str,
    name: Annotated[str | None, typer.Argument(help='The product, e.g. "Sony WH-1000XM6".')] = None,
    model: Annotated[str | None, typer.Option(help="The product, if not given first.")] = None,
    query: Annotated[
        str | None,
        typer.Option(help='A kind of product instead of one, e.g. "65 inch OLED TV".'),
    ] = None,
    make: Annotated[str | None, typer.Option(help="Brand, if the name lacks it.")] = None,
    features: Annotated[
        list[str] | None, typer.Option("--feature", "--features", help="Words every offer shows.")
    ] = None,
    market: Annotated[str | None, typer.Option(help="new, or used with refurbished.")] = None,
    min_price: Annotated[int | None, typer.Option(help="USD.")] = None,
    max_price: Annotated[int | None, typer.Option(help="USD.")] = None,
    limit: Annotated[int | None, typer.Option(help="Rows shown; at most 20.")] = None,
    destination: Annotated[
        str | None,
        typer.Option(help="US ZIP; stock for a ZIP is not available (the stores take none)."),
    ] = None,
    json_output: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """The current offers for one product across several stores."""
    arguments = locals().copy()
    arguments.pop("json_output")
    arguments["model"] = arguments.pop("name") or model
    _reply("offers", arguments, json_output=json_output)


def job(  # noqa: PLR0913, PLR0917 - public job query selectors
    kind: str,
    text: Annotated[
        str | None, typer.Argument(help='Title or keywords, e.g. "data engineer".')
    ] = None,
    query: Annotated[
        str | None, typer.Option(help="Title or keywords, if not given first.")
    ] = None,
    employer: Annotated[str | None, typer.Option(help="One company; its own board first.")] = None,
    destination: Annotated[str | None, typer.Option(help="City, ST, a state or remote.")] = None,
    radius_mi: Annotated[int | None, typer.Option(help="Miles around the city.")] = None,
    min_price: Annotated[int | None, typer.Option(help="Minimum yearly pay in USD.")] = None,
    start: Annotated[str | None, typer.Option(help="Posted on or after (YYYY-MM-DD).")] = None,
    features: Annotated[
        list[str] | None, typer.Option("--features", "--feature", help="Words each posting shows.")
    ] = None,
    sort: Annotated[str | None, typer.Option(help="newest (default) or pay.")] = None,
    limit: Annotated[int | None, typer.Option(help="Rows shown; at most 20.")] = None,
    json_output: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Job postings across job sites and an employer's own board."""
    arguments = locals().copy()
    arguments.pop("json_output")
    arguments["query"] = arguments.pop("text") or query
    _reply("offers", arguments, json_output=json_output)


def _offer_command(kind: str, command: Callable[..., None]) -> Callable[..., None]:
    # Typer needs the annotations. inspect.signature then shows the unbound arguments.
    callback = update_wrapper(partial(command, kind), command)
    callback.__dict__.pop("__wrapped__")
    return with_selector_help(kind, callback)


_OFFER_HELP = {
    "flight": "Find flights between two airports.",
    "calendar": "Find the cheapest day to fly within up to 31 consecutive days.",
    "hotel": "Find hotel rooms for a stay.",
    "rental": "Find vacation homes for a stay.",
    "train": "Find direct one way trains between London and Paris.",
    "car_rental": "Find airport rental cars.",
    "car_sale": "Find US cars for sale.",
    "car_check": (
        "Check one car by VIN, listing, or make, model, one year and mileage plus --max-price."
        " Topics: " + ", ".join(CAR_TOPICS["car_check"])
    ),
    "car_compare": "Compare two to five cars by listing or VIN.",
    "car_model": "Check a model. Topics: " + ", ".join(CAR_TOPICS["car_model"]),
    "home_rent": "Find US homes and apartments for rent.",
    "home_sale": "Find US homes for sale; --state sold for recent sales.",
    "home_check": "Check one home's rent (or --topic sale price) against comparable listings.",
    "product": "Compare one product's current offers across stores.",
    "job": "Find job postings across job sites and an employer's own board.",
}
for offer_kind in PUBLIC_KINDS["homes"]:
    home_command = home_check if offer_kind == "home_check" else homes
    offers_app.command(offer_kind, help=_OFFER_HELP[offer_kind])(
        _offer_command(offer_kind, home_command)
    )
offers_app.command("product", help=_OFFER_HELP["product"])(_offer_command("product", product))
offers_app.command("job", help=_OFFER_HELP["job"])(_offer_command("job", job))
for offer_family, offer_command in (("availability", availability), ("cars", cars)):
    for offer_kind in PUBLIC_KINDS[offer_family]:
        offers_app.command(offer_kind, help=_OFFER_HELP.get(offer_kind))(
            _offer_command(offer_kind, offer_command)
        )
    # Declared order, not a set difference: a set of strings iterates differently on every
    # run unless PYTHONHASHSEED is fixed, which made the registration order unstable.
    for offer_kind in (
        k for k in FAMILY_KINDS[offer_family] if k not in PUBLIC_KINDS[offer_family]
    ):
        offers_app.command(offer_kind, hidden=True)(_offer_command(offer_kind, offer_command))


GROUPS = (CliGroup("offers", offers_app),)
COMMANDS = (
    CliCommand(
        "availability",
        availability,
        hidden=True,
        help=KIND_HELP + " Use --end for checkout or return and --max-stops 0 for nonstop.",
    ),
    CliCommand("cars", cars, hidden=True),
)
