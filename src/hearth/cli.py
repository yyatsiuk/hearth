"""Command-line facade for the local service and its diagnostics."""

import asyncio
import importlib
import sqlite3
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial, update_wrapper
from pathlib import Path
from typing import Annotated, Any, cast
from urllib.parse import unquote, urlsplit

import typer
from pydantic import ValidationError

from hearth.availability_types import KIND_HELP, CarClass, Kind, Order
from hearth.browser_cli import app as browser_app
from hearth.cache import SQLiteCache
from hearth.cars.contracts import Kind as CarKind
from hearth.cars.contracts import ListingSort, Market, SaleState
from hearth.changes.target import (
    DEFAULT_MAX_CHARS as CHANGES_MAX_CHARS,
)
from hearth.changes.target import (
    MAX_MAX_CHARS,
    MIN_MAX_CHARS,
)
from hearth.cli_cars import with_selector_help
from hearth.cli_unlock import register as register_unlock
from hearth.config import Settings, paths
from hearth.daemon.client import ServiceError, reply_once
from hearth.daemon.lifecycle import DaemonUnavailable, ensure_running, probe_health, stop_daemon
from hearth.daemon.reply_protocol import ReplyCall
from hearth.document_output import validate_offset
from hearth.library import maintain, render_mirrors
from hearth.library.layout import remove as remove_mirror
from hearth.models import (
    BrowserChoice,
    DocStats,
    Document,
    TimeRange,
)
from hearth.offers import CAR_TOPICS, FAMILY_KINDS, PUBLIC_KINDS
from hearth.offers import DESCRIPTION as OFFERS_DESCRIPTION
from hearth.output import (
    allowed_roots,
    render_document,
    save_section,
)
from hearth.policy_files import PolicyError
from hearth.tool_sets import ToolSet

app = typer.Typer(
    no_args_is_help=True, help="Read public pages, search, map and crawl through a local daemon."
)
daemon_app = typer.Typer(no_args_is_help=True)
cache_app = typer.Typer(no_args_is_help=True)
recovery_app = typer.Typer(no_args_is_help=True)
offers_app = typer.Typer(no_args_is_help=True, help=OFFERS_DESCRIPTION)
library_app = typer.Typer(
    no_args_is_help=True, help="Docs mirrored as local Markdown files that agents search first."
)
app.add_typer(daemon_app, name="daemon")
app.add_typer(library_app, name="library")
app.add_typer(cache_app, name="cache")
app.add_typer(browser_app, name="browser")
app.add_typer(recovery_app, name="recovery")
app.add_typer(offers_app, name="offers")


def _guard[T](action: Callable[[], T]) -> T:
    try:
        return action()
    except PolicyError as exc:
        detail = " ".join(str(exc).split())
        typer.echo(
            f"Hearth: {detail}. Fix the policy file or HEARTH_POLICY_FILE, then retry.", err=True
        )
        raise typer.Exit(2) from None
    except (
        DaemonUnavailable,
        ServiceError,
        ValidationError,
        ValueError,
        OSError,
        sqlite3.OperationalError,
    ) as exc:
        typer.echo(f"Hearth: {exc}", err=True)
        raise typer.Exit(1) from None


def _reply(
    name: str, arguments: dict[str, Any], *, json_output: bool = False, overwrite: bool = False
) -> None:
    call = ReplyCall(
        cwd=str(Path.cwd()),
        arguments=arguments,
        source="cli",
        json_output=json_output,
        overwrite=overwrite,
    )
    reply = _guard(lambda: asyncio.run(reply_once(name, call)))
    if reply.tool_error:
        typer.echo(f"Hearth: {reply.text}", err=True)
        raise typer.Exit(1)
    typer.echo(reply.text)
    if reply.failed:
        raise typer.Exit(1)


def _local_document(url: str) -> Document:
    parsed = urlsplit(url)
    if parsed.netloc not in ("", "localhost"):
        raise ValueError("Remote file authorities are not allowed")
    path = Path(unquote(parsed.path)).resolve(strict=True)
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeError:
        return Document(
            url=url,
            final_url=path.as_uri(),
            status="unsupported",
            saved_path=str(path),
            error="Local file is not UTF-8 text",
            fetched_at=datetime.now(UTC),
            tier="direct",
        )
    return Document(
        url=url,
        final_url=path.as_uri(),
        status="ok",
        title=path.name,
        markdown=text,
        content_type="text",
        tier="direct",
        fetched_at=datetime.now(UTC),
        stats=DocStats(words=len(text.split()), chars=len(text)),
    )


# None keeps the config's [fallback.firecrawl] enabled setting.
Fallback = Annotated[
    bool | None,
    typer.Option(
        "--fallback/--no-fallback",
        help="Allow or refuse a paid Firecrawl read of a blocked page (default: config)",
    ),
]
FirstPage = Annotated[
    int,
    typer.Option(min=1, help="PDF only: read the window of pages starting at this page"),
]


@app.command()
def scrape(  # noqa: PLR0913, PLR0917 - CLI flags are the specified public interface
    url: str,
    full: bool = False,
    fresh: bool = False,
    max_chars: Annotated[int | None, typer.Option(min=1)] = None,
    offset: Annotated[int | None, typer.Option(min=0)] = None,
    json_output: Annotated[bool, typer.Option("--json")] = False,
    output: Annotated[Path | None, typer.Option("-o", "--output")] = None,
    allow_local: bool = False,
    section: Annotated[str | None, typer.Option(help="Number or title from `outline`")] = None,
    images: Annotated[bool, typer.Option(help="List content images as Markdown links")] = False,
    screenshots: Annotated[
        bool, typer.Option(help="Save the page top and its visuals as PNG files")
    ] = False,
    fallback: Fallback = None,
    first_page: FirstPage = 1,
    browser: Annotated[
        BrowserChoice,
        typer.Option(
            help=(
                "Auto follows the login and visitor-check fallback config; public or "
                "connected selects one reader"
            )
        ),
    ] = "auto",
    browser_recovery: Annotated[
        bool | None,
        typer.Option(
            "--browser-recovery/--no-browser-recovery",
            help="Retry a bot challenge in an owned browser (default: config)",
        ),
    ] = None,
    browser_http: Annotated[
        bool | None,
        typer.Option(
            "--browser-http/--no-browser-http",
            help=(
                "Try identified HTTP for public HTML and optional native HTTP for blocked files;"
                " --no-browser-http always renders HTML in Chrome"
            ),
        ),
    ] = None,
    timeout: Annotated[
        float | None, typer.Option(min=0, max=120, help="Hard read deadline in seconds")
    ] = None,
    query: Annotated[
        str | None,
        typer.Option(
            help="Find passages or JSON/XML fields. For CSV/XLSX, give row values and "
            "the exact column name; --offset continues the rows, -o writes them all."
        ),
    ] = None,
) -> None:
    """Read a URL as Markdown (HTTPS if omitted), or save the complete document with -o."""
    if timeout is not None and timeout <= 0:
        raise typer.BadParameter("timeout must be greater than zero")
    if urlsplit(url).scheme != "file":
        _reply(
            "scrape",
            {
                "url": url,
                "mode": "full" if full else "main",
                "fresh": fresh,
                "offset": offset,
                "section": section,
                "images": images,
                "screenshots": screenshots,
                "first_page": first_page,
                "fallback": fallback,
                "save_to": str(output) if output else None,
                "browser": browser,
                "browser_recovery": browser_recovery,
                "browser_http": browser_http,
                "timeout_s": timeout,
                "query": query,
                **({"max_chars": max_chars} if max_chars is not None else {}),
            },
            json_output=json_output,
        )
        return
    _guard(lambda: validate_offset(query, offset))
    settings = _guard(Settings)
    if max_chars is None:
        max_chars = settings.output.default_max_chars
    if browser == "connected":
        raise typer.BadParameter("Connected browser reads require HTTP(S)")
    if not allow_local:
        raise typer.BadParameter("file:// needs --allow-local; it is available only in the CLI")
    document = _guard(lambda: _local_document(url))
    if output and document.ok:
        saved = _guard(
            lambda: save_section(document, section, output, allowed_roots(Path.cwd(), settings))
        )
        document = document.model_copy(update={"saved_path": saved})
    if json_output:
        typer.echo(document.model_dump_json(indent=2))
    else:
        typer.echo(
            _guard(lambda: render_document(document, max_chars, offset, section, query=query))
        )
    if not document.ok:
        raise typer.Exit(1)


@app.command(
    hidden=True, help=KIND_HELP + " Use --end for checkout or return and --max-stops 0 for nonstop."
)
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


@app.command(hidden=True)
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
    for offer_kind in set(FAMILY_KINDS[offer_family]) - set(PUBLIC_KINDS[offer_family]):
        offers_app.command(offer_kind, hidden=True)(_offer_command(offer_kind, offer_command))


@app.command()
def outline(
    url: str,
    full: bool = False,
    fresh: bool = False,
    section: Annotated[
        str | None, typer.Option(help="List only this section's subsections")
    ] = None,
    first_page: FirstPage = 1,
) -> None:
    """Show a page's numbered sections with token sizes; read one with scrape --section."""
    _reply(
        "outline",
        {
            "url": url,
            "mode": "full" if full else "main",
            "fresh": fresh,
            "section": section,
            "first_page": first_page,
        },
    )


# The MCP tools' `lang`, under the same name and with the same meaning (models.Language).
Lang = Annotated[
    str | None,
    typer.Option(
        help="Language of the pages wanted: a code such as uk or de-DE, or all. Unset: an "
        "ASCII query gets the engines' default (English), any other query all languages."
    ),
]


@app.command()
def search(  # noqa: PLR0913, PLR0917 - Typer exposes each search option.
    query: str,
    count: Annotated[int, typer.Option("-n", min=1, max=50)] = 10,
    time_range: Annotated[TimeRange | None, typer.Option("--time")] = None,
    site: str | None = None,
    lang: Lang = None,
    scrape_top: Annotated[int, typer.Option("--scrape", min=0, max=5)] = 0,
    max_chars_each: Annotated[
        int,
        typer.Option(
            min=200,
            max=30_000,
            help="Maximum characters of passages or matching CSV/XLSX rows per --scrape page",
        ),
    ] = 6000,
    deep: Annotated[
        bool,
        typer.Option(
            "--deep", help="Read the first results to rank them and show short matching passages"
        ),
    ] = False,
    fallback: Fallback = None,
    json_output: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Search the web, mark matched primary records, and report engine health."""
    _reply(
        "search",
        {
            "query": query,
            "max_results": count,
            "time_range": time_range,
            "site": site,
            "lang": lang,
            "scrape_top": scrape_top,
            "max_chars_each": max_chars_each,
            "deep": deep,
            "fallback": fallback,
        },
        json_output=json_output,
    )


@app.command()
def evidence(  # noqa: PLR0913, PLR0917 - CLI flags are the specified public interface
    question: str,
    max_chars: Annotated[int, typer.Option(min=1000, max=30_000)] = 4000,
    pages: Annotated[int, typer.Option(min=1, max=5)] = 5,
    wait_s: Annotated[
        float | None,
        typer.Option(
            min=1,
            max=30,
            help="Seconds for the reads after the search (default 6). Unset, the reply may "
            "wait up to 6 s more for a top-three result still being read and asks every --url "
            "despite hearth's own pacing; set, it is a hard limit.",
        ),
    ] = None,
    time_range: Annotated[TimeRange | None, typer.Option("--time", "--time-range")] = None,
    site: str | None = None,
    lang: Lang = None,
    url: Annotated[
        list[str] | None,
        typer.Option("--url", help="Ask these pages instead of searching (up to five)"),
    ] = None,
) -> None:
    """Quote source passages. For CSV/XLSX, include row values and the exact column name."""
    if url and len(url) > 5:
        raise typer.BadParameter("At most five --url values", param_hint="--url")
    _reply(
        "evidence",
        {
            "question": question,
            "max_chars": max_chars,
            "pages": pages,
            "wait_s": wait_s,
            "time_range": time_range,
            "site": site,
            "lang": lang,
            "urls": url,
        },
    )


@app.command("batch-search")
def batch_search(  # noqa: PLR0913, PLR0917 - Typer exposes each shared search option.
    queries: list[str],
    count: Annotated[int, typer.Option("-n", min=1, max=50)] = 10,
    time_range: Annotated[TimeRange | None, typer.Option("--time")] = None,
    site: str | None = None,
    lang: Lang = None,
    categories: str | None = None,
    scrape_top: Annotated[int, typer.Option("--scrape", min=0, max=5)] = 0,
    max_chars_each: Annotated[
        int,
        typer.Option(
            min=200,
            max=30_000,
            help="Maximum characters of passages or matching CSV/XLSX rows per --scrape page",
        ),
    ] = 6000,
    deep: Annotated[
        bool,
        typer.Option(
            "--deep", help="Read the first results to rank them and show short matching passages"
        ),
    ] = False,
    fallback: Fallback = None,
    json_output: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Search 1-10 queries concurrently and report each query's engine health."""
    _reply(
        "batch_search",
        {
            "queries": queries,
            "max_results": count,
            "time_range": time_range,
            "site": site,
            "lang": lang,
            "categories": categories,
            "scrape_top": scrape_top,
            "max_chars_each": max_chars_each,
            "deep": deep,
            "fallback": fallback,
        },
        json_output=json_output,
    )


@app.command("batch-scrape")
def batch_scrape(
    urls: list[str],
    output: Annotated[Path | None, typer.Option("-o", "--output")] = None,
    overwrite: bool = False,
    fallback: Fallback = None,
    query: Annotated[
        str | None, typer.Option(help="Select passages or CSV/XLSX rows from each URL.")
    ] = None,
    max_chars_each: Annotated[
        int,
        typer.Option(
            "--max-chars-each",
            "--max-chars",
            min=1,
            max=30_000,
            help="Character budget per page (--max-chars is the same option)",
        ),
    ] = 8000,
) -> None:
    """Read several URLs, optionally replacing a previously indexed output run."""
    _reply(
        "batch_scrape",
        {
            "urls": urls,
            "out_dir": str(output) if output else None,
            "fallback": fallback,
            "query": query,
            "max_chars_each": max_chars_each,
        },
        overwrite=overwrite,
    )


@app.command()
def changes(
    target: Annotated[
        str,
        typer.Argument(
            help="pypi:<name>, npm:<name>, github:<owner>/<repo>, a project URL, or python, "
            "node, go, rust, postgresql, kubernetes, php or ruby"
        ),
    ],
    since: Annotated[
        str | None,
        typer.Option(help="YYYY-MM-DD; without it, the current and previous release only"),
    ] = None,
    max_chars: Annotated[
        int, typer.Option(min=MIN_MAX_CHARS, max=MAX_MAX_CHARS, help="Size of the whole reply")
    ] = CHANGES_MAX_CHARS,
    json_output: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Releases since a date with their release notes, or a language's latest release."""
    _reply(
        "changes",
        {"target": target, "since": since, "max_chars": max_chars},
        json_output=json_output,
    )


@app.command("map")
def site_map(
    url: str,
    search: str | None = None,
    limit: Annotated[int, typer.Option(min=1, max=50_000)] = 500,
    json_output: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """List URLs from a site's sitemaps and start page."""
    _reply("map", {"url": url, "search": search, "limit": limit}, json_output=json_output)


@app.command()
def crawl(
    url: str,
    output: Annotated[Path, typer.Option("-o", "--output")],
    limit: Annotated[int, typer.Option(min=1, max=500)] = 25,
    depth: Annotated[int, typer.Option(min=0, max=10)] = 2,
    include: Annotated[
        list[str] | None,
        typer.Option(help="Path glob to follow (default: the start URL's folder; '/*': the site)"),
    ] = None,
    exclude: Annotated[list[str] | None, typer.Option(help="Path glob not to follow")] = None,
    overwrite: bool = False,
) -> None:
    """Write a robots-aware crawl of the start URL's folder and its index to a directory."""
    _reply(
        "crawl",
        {
            "url": url,
            "out_dir": str(output),
            "limit": limit,
            "max_depth": depth,
            "include": include,
            "exclude": exclude,
        },
        overwrite=overwrite,
    )


@library_app.command("add")
def library_add(
    url: str,
    limit: Annotated[int | None, typer.Option(min=1, max=500)] = None,
    depth: Annotated[int | None, typer.Option(min=0, max=10)] = None,
) -> None:
    """Mirror the docs subtree at URL (its folder and below) into the library."""
    _reply("cli_library_add", {"url": url, "limit": limit, "depth": depth})


@library_app.command("refresh")
def library_refresh(name: Annotated[str | None, typer.Argument()] = None) -> None:
    """Re-crawl every mirror, or the one named by host, host/name or root URL."""
    _reply("cli_library_refresh", {"name": name})


@library_app.command("sync")
def library_sync(
    project: Annotated[Path, typer.Option(help="Project folder with lockfiles")] = Path(),
    limit: Annotated[int, typer.Option(min=1, max=500)] = 100,
    depth: Annotated[int, typer.Option(min=0, max=10)] = 2,
    dry_run: bool = False,
) -> None:
    """Mirror docs for the project's direct dependencies at their locked versions."""
    _reply(
        "cli_library_sync",
        {"project": str(project), "limit": limit, "depth": depth, "dry_run": dry_run},
    )


@library_app.command("search")
def library_search(
    query: str,
    site: Annotated[str | None, typer.Option(help="Limit to one host")] = None,
    limit: Annotated[int, typer.Option(min=1, max=50)] = 10,
) -> None:
    """Ranked sections with file paths and line ranges; read only those lines."""
    _reply("library_search", {"query": query, "site": site, "limit": limit})


@library_app.command("list")
def library_list() -> None:
    """Mirrors with their root URLs, pages and size, and the library's budget."""
    _reply("library_list", {})


@library_app.command("remove")
def library_remove(name: str) -> None:
    """Delete a mirror by host, host/name or root URL."""
    settings = _guard(Settings).library
    removed = _guard(lambda: remove_mirror(paths().library, name))
    if not removed:
        raise typer.BadParameter(f"No mirror matches {name!r}; see `hearth library list`.")
    live = _guard(lambda: maintain(paths().library, settings))
    typer.echo(
        f"Removed {len(removed)} generation(s).\n"
        + render_mirrors(live, paths().library, settings.max_bytes)
    )


@library_app.command("path")
def library_path() -> None:
    """Print the library folder, for agents and scripts."""
    typer.echo(str(paths().library))


@app.command("crawl-status")
def crawl_status(job_id: str) -> None:
    """Show a crawl job that outlived the initial command."""
    _reply("crawl_status", {"job_id": job_id})


@app.command()
def mcp(
    tools: Annotated[
        ToolSet | None,
        typer.Option(
            help=(
                "core (5 tools), small (4), research (6), or all (15, with offers). "
                "Default: mcp.tools (core)."
            )
        ),
    ] = None,
) -> None:
    """Run the stdio MCP server."""
    from hearth.mcp_server import main  # noqa: PLC0415 - keep ordinary CLI startup small

    main(tools)


@daemon_app.command("start")
def daemon_start() -> None:
    health = _guard(lambda: asyncio.run(ensure_running()))
    typer.echo(
        f"Daemon running: PID {health.pid}, version {health.version}, build {health.build_id}"
        if health
        else "Daemon is reachable; health response is busy."
    )


@daemon_app.command("stop")
def daemon_stop() -> None:
    stopped = _guard(lambda: asyncio.run(stop_daemon()))
    typer.echo("Daemon stopped." if stopped else "Daemon is not running.")


@daemon_app.command("status")
def daemon_status() -> None:
    health = _guard(lambda: asyncio.run(probe_health()))
    if health is None:
        typer.echo("Daemon is not running.")
        raise typer.Exit(1)
    typer.echo(health.model_dump_json(indent=2))


@daemon_app.command("logs")
def daemon_logs(lines: Annotated[int, typer.Option(min=1)] = 20) -> None:
    def tail() -> str:
        if not paths().log_file.exists():
            return "No daemon logs yet."
        with paths().log_file.open(encoding="utf-8") as stream:
            return "".join(deque(stream, maxlen=lines)).rstrip()

    typer.echo(_guard(tail))


@app.command()
def setup(
    dry_run: Annotated[bool, typer.Option(help="Print the plan without making changes.")] = False,
    quick: Annotated[bool, typer.Option(help="Skip the live search query.")] = False,
    register: Annotated[
        bool, typer.Option(help="Only offer to register installed agent clients.")
    ] = False,
) -> None:
    """Set up the reader and optional web search, then offer to connect agents."""
    from hearth.setup import run_setup  # noqa: PLC0415

    def run() -> int:
        try:
            return run_setup(dry_run=dry_run, quick=quick, register=register, emit=typer.echo)
        except OSError as exc:
            raise ValueError(
                f"{exc}. Check HEARTH_HOME paths and write permissions, then retry."
            ) from exc

    raise typer.Exit(_guard(run))


@app.command()
def doctor(
    quick: Annotated[
        bool, typer.Option(help="Check the engine list without sending queries.")
    ] = False,
    verbose: Annotated[
        bool, typer.Option(help="Show full diagnostics and test each engine.")
    ] = False,
) -> None:
    """Show what works and how to fix missing setup."""

    from hearth.doctor import diagnose, render_doctor  # noqa: PLC0415

    report = _guard(lambda: asyncio.run(diagnose(quick=quick, exhaustive=verbose)))
    typer.echo(render_doctor(report, compact=not verbose))
    raise typer.Exit(report.exit_code)


@app.command()
def stats(days: Annotated[int, typer.Option(min=1)] = 7) -> None:
    """Summarise recent requests from the rotated daemon logs."""
    from hearth.stats import collect_stats, render_stats  # noqa: PLC0415

    typer.echo(_guard(lambda: render_stats(asyncio.run(collect_stats(days=days)))))


@cache_app.command("stats")
def cache_stats() -> None:
    typer.echo(_guard(lambda: asyncio.run(SQLiteCache().stats())))


@cache_app.command("clear")
def cache_clear() -> None:
    _guard(lambda: asyncio.run(SQLiteCache().clear()))
    typer.echo("Cache cleared.")


@recovery_app.command("reset")
def recovery_reset() -> None:
    """Delete idle recovery profiles; active readers keep their state until they finish."""
    from hearth.engine.browser_recovery.browser import reset_profiles  # noqa: PLC0415

    deleted, busy = _guard(lambda: asyncio.run(reset_profiles()))
    typer.echo(f"Recovery profiles deleted: {deleted}; busy: {busy}.")


register_unlock(app, _guard)


@app.command(
    "eval",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
    add_help_option=False,
)
def eval_command(context: typer.Context) -> None:
    """Run the eval kit (capture, run, baseline, compare)."""
    try:
        module = importlib.import_module("hearth.evalkit.cli")
    except ModuleNotFoundError as exc:
        if exc.name not in ("hearth.evalkit", "hearth.evalkit.cli"):
            raise
        typer.echo("The eval kit is not installed in this environment.")
        raise typer.Exit(1) from None
    eval_app = cast(typer.Typer, module.eval_app)
    eval_app(args=context.args, prog_name="hearth eval")


if __name__ == "__main__":
    app()
