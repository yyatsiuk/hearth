"""Commands that make one request and print one answer: scrape, outline and the searches."""

import re
import sys
from datetime import UTC, datetime
from pathlib import Path, PureWindowsPath
from typing import Annotated
from urllib.parse import unquote, urlsplit

import typer

from hearth.cli.common import (
    Fallback,
    GuardBrowser,
    NoFallback,
    _guard,
    _reply,
    app,
)
from hearth.models import (
    BrowserChoice,
    DocStats,
    Document,
    ScrapeOptions,
    TimeRange,
)

_DRIVE = re.compile(r"/*([A-Za-z])[:|](.*)", re.DOTALL)


def _file_url_path(url_path: str, *, windows: bool) -> str:
    """The local path a `file:` URL's path names. Windows writes `/C:/a` for `C:\\a`."""
    if not windows:
        return unquote(url_path)
    # Not the standard library's nturl2path: it is going away, and reads a drive differently
    # since Python 3.14.
    path = url_path[2:] if url_path.startswith("///") else url_path  # an empty host
    found = _DRIVE.fullmatch(path)
    drive, rest = (f"{found[1].upper()}:", found[2]) if found else ("", path)
    if ":" in rest or "|" in rest:  # a second drive, or a stream inside a file
        raise ValueError("Not a path on this computer")
    converted = drive + unquote(rest.replace("/", "\\"))
    if PureWindowsPath(converted).drive.startswith("\\\\"):  # file:////server/share
        raise ValueError("Remote file authorities are not allowed")
    return converted


def _local_document(url: str) -> Document:
    parsed = urlsplit(url)
    if parsed.netloc not in ("", "localhost"):
        raise ValueError("Remote file authorities are not allowed")
    path = Path(_file_url_path(parsed.path, windows=sys.platform == "win32")).resolve(strict=True)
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


def _positive_timeout(value: float | None) -> float | None:
    if value is not None and value <= 0:
        raise typer.BadParameter("timeout must be greater than zero")
    return value


ReadTimeout = Annotated[
    float | None,
    typer.Option(
        max=120, callback=_positive_timeout, help="Hard read deadline in seconds, above 0"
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
    offset: Annotated[
        int | None,
        typer.Option(
            min=0, help="Where to start; with --query, passages come from the text after it"
        ),
    ] = None,
    json_output: Annotated[bool, typer.Option("--json")] = False,
    output: Annotated[Path | None, typer.Option("-o", "--output")] = None,
    allow_local: Annotated[
        bool,
        typer.Option(
            help="Read local file:// URLs. Private network addresses require "
            "policy_defaults.allow_private_hosts."
        ),
    ] = False,
    section: Annotated[str | None, typer.Option(help="Number or title from `outline`")] = None,
    images: Annotated[bool, typer.Option(help="List content images as Markdown links")] = False,
    screenshots: Annotated[
        bool,
        typer.Option(
            help="Save pictures and name the files: the page top and its visuals, or a PDF's page"
        ),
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
    timeout: ReadTimeout = None,
    query: Annotated[
        str | None,
        typer.Option(
            help="Find passages (4,600 characters initially) or JSON/XML fields. "
            "For CSV/XLSX, give row values and the exact column name; "
            "--offset continues the rows, -o writes them all."
        ),
    ] = None,
) -> None:
    """Read a URL as Markdown (HTTPS if omitted), or save the complete document with -o."""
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
            allow_local=allow_local,
        )
        return
    from hearth.config import Settings  # noqa: PLC0415
    from hearth.output.files import save_section  # noqa: PLC0415
    from hearth.output.paths import allowed_roots  # noqa: PLC0415
    from hearth.output.render import render_document  # noqa: PLC0415
    from hearth.reading.continuation import paginating  # noqa: PLC0415
    from hearth.tools.caller import replying  # noqa: PLC0415

    settings = _guard(Settings)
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
        with (
            replying("cli", "scrape"),
            paginating(
                url,
                ScrapeOptions(mode="full" if full else "main"),
                section=section,
                query=query,
                max_chars=max_chars,
                local=True,
            ),
        ):
            typer.echo(
                _guard(
                    lambda: render_document(
                        document,
                        max_chars,
                        offset,
                        section,
                        query=query,
                        default_max_chars=settings.output.default_max_chars,
                    )
                )
            )
    if not document.ok:
        raise typer.Exit(1)


@app.command()
def outline(  # noqa: PLR0913, PLR0917 - CLI flags
    url: str,
    full: bool = False,
    fresh: bool = False,
    section: Annotated[
        str | None, typer.Option(help="List only this section's subsections")
    ] = None,
    first_page: FirstPage = 1,
    timeout: ReadTimeout = None,
    no_fallback: NoFallback = False,
    browser: GuardBrowser = "auto",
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
            "timeout_s": timeout,
        },
        no_fallback=no_fallback,
        public_only=browser == "public",
    )


# The MCP tools' `lang`, under the same name and with the same meaning (models.Language).
Lang = Annotated[
    str | None,
    typer.Option(
        help="Language of the pages wanted: a code such as uk or de-DE, or all. Unset: an "
        "ASCII query uses engine defaults. Other queries use all languages, except when "
        "DuckDuckGo Web can infer a locale from the letters."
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
            help="Seconds for reads (default 6 after search, 30 for named URLs). Unset, the reply "
            "may wait up to 6 s more for a top-three result still being read and asks every --url "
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
    no_fallback: NoFallback = False,
    browser: GuardBrowser = "auto",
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
        no_fallback=no_fallback,
        public_only=browser == "public",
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
    max_chars: Annotated[
        int,
        typer.Option(
            min=10_000,
            max=60_000,
            help="Maximum characters of the whole reply, shared between the queries",
        ),
    ] = 18_000,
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
            "max_chars": max_chars,
            "deep": deep,
            "fallback": fallback,
        },
        json_output=json_output,
    )
